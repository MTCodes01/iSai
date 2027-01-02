"""
player.py — iSai Music Player
================================
Manages per-guild audio playback state including:
  - An async FIFO queue of Song objects backed by SQLite
  - FFmpeg-based audio streaming via discord.py's VoiceClient
  - Looping modes: single-song and entire-queue
  - Graceful error handling and automatic playback of the next track

Architecture notes:
  • One GuildPlayer instance is created per Discord guild (server) and stored
    in a dict keyed by guild_id.
  • The _play_next() coroutine is invoked automatically after each track ends
    via the FFmpeg 'after' callback, which runs in a thread-pool executor.
"""

import asyncio
import ctypes
import logging
import random
import sys
from pathlib import Path
from typing import Optional, List

import discord
from discord.ext import commands

from bot.config import FFMPEG_PATH, DEFAULT_VOLUME, DB_FILE
from bot.music_library import Song, MusicLibrary
import bot.db as db

log = logging.getLogger("iSai.player")

# ---------------------------------------------------------------------------
# FFmpeg options
# ---------------------------------------------------------------------------

FFMPEG_OPTIONS: dict[str, str] = {
    "options": "-vn -sn -dn -nostdin -threads 1",  # audio only, single decode thread
}


def _release_memory() -> None:
    """Trigger GC and return freed heap pages to the OS on Linux (glibc)."""
    import gc
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass

FFMPEG_BEFORE_OPTIONS: str = (
    "-reconnect 1 "
    "-reconnect_streamed 1 "
    "-reconnect_delay_max 5"
)


# ---------------------------------------------------------------------------
# Guild Player
# ---------------------------------------------------------------------------

class GuildPlayer:
    def __init__(self, guild_id: int, library: Optional[MusicLibrary] = None, db_file: Path = DB_FILE) -> None:
        self.guild_id: int = guild_id
        self.library: Optional[MusicLibrary] = library
        self.db_file: Path = db_file
        self.voice_client: Optional[discord.VoiceClient] = None

        self._playing: bool = False
        self._is_manual_stop: bool = False
        self._skip_loop_once: bool = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        # Load state once into memory and clear any stale current_song from a prior run
        self._state: dict = db.get_player_state(self.guild_id, db_file=self.db_file)
        self._state['current_song'] = None
        db.update_player_state(self.guild_id, db_file=self.db_file, current_song_json=None)

    # --- Properties backed by in-memory cache + SQLite ---

    @property
    def current(self) -> Optional[Song]:
        return self._state.get('current_song')

    @current.setter
    def current(self, value: Optional[Song]):
        self._state['current_song'] = value
        db.update_player_state(self.guild_id, db_file=self.db_file, current_song_json=value)

    @property
    def queue(self) -> List[Song]:
        return db.get_queue(self.guild_id, db_file=self.db_file)

    @property
    def queue_length(self) -> int:
        return db.get_queue_length(self.guild_id, db_file=self.db_file)

    @property
    def history(self) -> List[Song]:
        return db.get_history(self.guild_id, db_file=self.db_file)

    @property
    def loop_song(self) -> bool:
        return bool(self._state.get('loop_song', False))

    @loop_song.setter
    def loop_song(self, value: bool):
        self._state['loop_song'] = bool(value)
        db.update_player_state(self.guild_id, db_file=self.db_file, loop_song=bool(value))

    @property
    def loop_queue(self) -> bool:
        return bool(self._state.get('loop_queue', False))

    @loop_queue.setter
    def loop_queue(self, value: bool):
        self._state['loop_queue'] = bool(value)
        db.update_player_state(self.guild_id, db_file=self.db_file, loop_queue=bool(value))

    @property
    def autoplay(self) -> bool:
        return bool(self._state.get('autoplay', False))

    @autoplay.setter
    def autoplay(self, value: bool):
        self._state['autoplay'] = bool(value)
        db.update_player_state(self.guild_id, db_file=self.db_file, autoplay=bool(value))

    @property
    def text_channel_id(self) -> Optional[int]:
        return self._state.get('text_channel_id')

    @text_channel_id.setter
    def text_channel_id(self, value: Optional[int]):
        self._state['text_channel_id'] = value
        db.update_player_state(self.guild_id, db_file=self.db_file, text_channel_id=value)

    @property
    def last_message_id(self) -> Optional[int]:
        return self._state.get('last_message_id')

    @last_message_id.setter
    def last_message_id(self, value: Optional[int]):
        self._state['last_message_id'] = value
        db.update_player_state(self.guild_id, db_file=self.db_file, last_message_id=value)

    @property
    def volume(self) -> float:
        vol = self._state.get('volume')
        return DEFAULT_VOLUME if vol is None else float(vol)

    # ------------------------------------------------------------------
    # Connection helpers
    # ------------------------------------------------------------------

    async def connect(self, channel: discord.VoiceChannel) -> discord.VoiceClient:
        if self.voice_client and self.voice_client.is_connected():
            if self.voice_client.channel.id != channel.id:
                await self.voice_client.move_to(channel)
        else:
            self.voice_client = await channel.connect()
        self._loop = self.voice_client.client.loop
        return self.voice_client

    async def disconnect(self) -> None:
        db.clear_queue(self.guild_id, db_file=self.db_file)
        self.current = None
        self.loop_song = False
        self.loop_queue = False
        self.autoplay = False
        db.clear_history(self.guild_id, db_file=self.db_file)
        self._playing = False

        if self.voice_client:
            if self.voice_client.is_playing() or self.voice_client.is_paused():
                self._is_manual_stop = True
            self.voice_client.stop()
            await self.voice_client.disconnect()
            self.voice_client = None
        self._state.clear()
        _release_memory()

    # ------------------------------------------------------------------
    # Queue management
    # ------------------------------------------------------------------

    def enqueue(self, song: Song) -> int:
        return db.enqueue(self.guild_id, song, db_file=self.db_file)

    def clear_queue(self) -> None:
        db.clear_queue(self.guild_id, db_file=self.db_file)

    def shuffle_queue(self) -> None:
        db.shuffle_queue(self.guild_id, db_file=self.db_file)

    def set_volume(self, volume: float) -> None:
        vol = max(0.0, min(1.0, volume))
        self._state['volume'] = vol
        db.update_player_state(self.guild_id, db_file=self.db_file, volume=vol)
        if self.voice_client and self.voice_client.source:
            if getattr(self.voice_client.source, "volume", None) is not None:
                self.voice_client.source.volume = vol

    # ------------------------------------------------------------------
    # Playback control
    # ------------------------------------------------------------------

    async def play(self, song: Song, text_channel: discord.TextChannel = None) -> None:
        self.current = song
        await self._stream(song, text_channel)

    async def start(self, text_channel: discord.TextChannel = None) -> None:
        if self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused()):
            return
        self._playing = False
        self._is_manual_stop = False
        await self._play_next(text_channel)

    async def skip(self, text_channel: discord.TextChannel = None) -> Optional[Song]:
        skipped = self.current

        if self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused()):
            self._is_manual_stop = False
            self._skip_loop_once = True
            self.voice_client.stop()
        else:
            self._skip_loop_once = True
            await self._play_next(text_channel)

        return skipped

    async def prev(self, text_channel: discord.TextChannel = None) -> Optional[Song]:
        prev_song = db.pop_history(self.guild_id, db_file=self.db_file)
        if not prev_song:
            return None
            
        curr = self.current
        if curr:
            db.push_front(self.guild_id, curr, db_file=self.db_file)
            self.current = None
            
        db.push_front(self.guild_id, prev_song, db_file=self.db_file)
        
        if self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused()):
            self._is_manual_stop = False
            self._skip_loop_once = True
            self.voice_client.stop()
        else:
            self._skip_loop_once = True
            await self._play_next(text_channel)
            
        return prev_song

    async def stop(self) -> None:
        db.clear_queue(self.guild_id, db_file=self.db_file)
        self.current = None
        self.loop_song = False
        self._playing = False

        if self.voice_client:
            if self.voice_client.is_playing() or self.voice_client.is_paused():
                self._is_manual_stop = True
            self.voice_client.stop()
            
        await self._remove_buttons_from_last_message()
        _release_memory()

    def pause(self) -> bool:
        if self.voice_client and self.voice_client.is_playing():
            self.voice_client.pause()
            return True
        return False

    def resume(self) -> bool:
        if self.voice_client and self.voice_client.is_paused():
            self.voice_client.resume()
            return True
        return False

    # ------------------------------------------------------------------
    # Internal playback engine
    # ------------------------------------------------------------------

    async def _remove_buttons_from_last_message(self, text_channel: discord.TextChannel = None):
        if not text_channel and self.text_channel_id and self.voice_client:
            text_channel = self.voice_client.client.get_channel(self.text_channel_id)
        if text_channel and self.last_message_id:
            try:
                msg = await text_channel.fetch_message(self.last_message_id)
                await msg.edit(view=None)
            except Exception as e:
                log.debug("Failed to remove buttons from last message: %s", e)
            self.last_message_id = None

    async def _play_next(self, text_channel: discord.TextChannel = None) -> None:
        if not self.voice_client or not self.voice_client.is_connected():
            self._playing = False
            return

        if self._loop is None:
            self._loop = asyncio.get_running_loop()

        if text_channel:
            self.text_channel_id = text_channel.id
        elif self.text_channel_id:
            text_channel = self.voice_client.client.get_channel(self.text_channel_id)

        curr = self.current
        next_song = None

        skip_loop = self._skip_loop_once
        self._skip_loop_once = False

        if self.loop_song and curr and not skip_loop:
            next_song = curr
        else:
            if curr:
                if self.loop_queue:
                    db.enqueue(self.guild_id, curr, db_file=self.db_file)
                db.push_history(self.guild_id, curr, db_file=self.db_file)
                
            next_song = db.pop_next(self.guild_id, db_file=self.db_file)
            
            if not next_song and self.autoplay and self.library:
                next_song = self._get_autoplay_song()
                
        if not next_song:
            self._playing = False
            self.current = None
            log.info("[Guild %d] Queue finished.", self.guild_id)
            asyncio.create_task(self._remove_buttons_from_last_message(text_channel))
            return

        self.current = next_song
        self._playing = True
        
        if text_channel:
            try:
                from bot.commands import PlayerControls
                from bot.utils import make_embed, format_duration
                
                fields = [
                    ("Artist", next_song.artist, True),
                    ("Duration", format_duration(next_song.duration) if next_song.duration else "Unknown", True),
                ]
                if next_song.album and next_song.album != 'Unknown Album':
                    fields.append(("Album", next_song.album, True))
                
                embed = make_embed(
                    title="▶️ Now Playing",
                    description=f"**{next_song.title}**",
                    fields=fields,
                )
                
                async def send_or_edit():
                    view = PlayerControls(self.guild_id, self.voice_client.channel.id if self.voice_client else None)
                    msg = None
                    if self.last_message_id:
                        try:
                            msg = await text_channel.fetch_message(self.last_message_id)
                            await msg.edit(embed=embed, view=view)
                        except Exception:
                            msg = None
                            
                    if not msg:
                        msg = await text_channel.send(embed=embed, view=view)
                        self.last_message_id = msg.id

                asyncio.create_task(send_or_edit())
            except Exception as e:
                log.error("Failed to send Now Playing message: %s", e)

        await self._stream(next_song, text_channel)

    def _get_autoplay_song(self) -> Optional[Song]:
        if not self.library:
            return None

        history = self.history
        recent_artists = list({song.artist for song in history if not getattr(song, 'is_stream', False)})
        history_paths = {song.path for song in history}

        if recent_artists:
            chosen_artist = random.choice(recent_artists)
            results = self.library.search(chosen_artist, limit=100, threshold=50)
            valid_songs = [s for s, score in results if s.path not in history_paths]
            if valid_songs:
                return random.choice(valid_songs)
        
        all_valid = [s for s in self.library.songs if s.path not in history_paths]
        if all_valid:
            return random.choice(all_valid)
            
        return self.library.get_random()

    async def _stream(self, song: Song, text_channel: discord.TextChannel = None) -> None:
        if not self.voice_client or not self.voice_client.is_connected():
            self._playing = False
            return

        if self._loop is None:
            self._loop = asyncio.get_running_loop()

        try:
            if getattr(song, "is_unresolved", False):
                from bot.yt_stream import search_song
                log.info("Resolving stream URL for '%s'...", song.title)
                info = await search_song(song.path)
                if info and "url" in info:
                    song.path = info["url"]
                    song.stream_headers = info.get("http_headers")
                    song.duration = info.get("duration") or song.duration
                    song.is_unresolved = False
                    self.current = song # Save resolved metadata
                else:
                    raise Exception(f"Could not resolve stream URL for {song.path}")

            options = dict(FFMPEG_OPTIONS)
            if song.is_stream:
                import shlex
                before_opts = FFMPEG_BEFORE_OPTIONS
                if getattr(song, "stream_headers", None):
                    headers_str = "".join(f"{k}: {v}\r\n" for k, v in song.stream_headers.items())
                    before_opts = f"-headers {shlex.quote(headers_str)} " + before_opts
                options["before_options"] = before_opts

            vol = self.volume
            source = discord.FFmpegPCMAudio(
                song.path,
                executable=FFMPEG_PATH,
                **options,
            )
            source = discord.PCMVolumeTransformer(source, volume=vol)
        except Exception as exc:
            log.error("Failed to create audio source for '%s': %s", song.title, exc)
            asyncio.get_running_loop().create_task(self._play_next(text_channel))
            return

        def after_callback(error: Optional[Exception]) -> None:
            if error:
                log.error("Playback error for '%s': %s", song.title, error)

            is_manual = self._is_manual_stop
            self._is_manual_stop = False
            if is_manual:
                self._playing = False
                return

            if self._loop:
                coro = self._play_next(text_channel)
                asyncio.run_coroutine_threadsafe(coro, self._loop)

        self.voice_client.play(source, after=after_callback)
        conn = getattr(self.voice_client, "_connection", None)
        dave_ver = getattr(conn, "dave_protocol_version", None)
        dave_sess = getattr(conn, "dave_session", None)
        dave_ready = getattr(dave_sess, "ready", None) if dave_sess else False
        can_encrypt = getattr(conn, "can_encrypt", None)
        vc_mode = getattr(self.voice_client, "mode", None)
        log.info(
            "[Guild %d] Now playing: %s — %s (stream=%s, volume=%.0f%%, mode=%s, dave_ver=%s, dave_ready=%s, can_encrypt=%s, opus=%s)",
            self.guild_id, song.artist, song.title, song.is_stream, vol * 100,
            vc_mode, dave_ver, dave_ready, can_encrypt, discord.opus.is_loaded(),
        )


# ---------------------------------------------------------------------------
# Player Registry
# ---------------------------------------------------------------------------

class PlayerManager:
    def __init__(self, library: Optional[MusicLibrary] = None, db_file: Path = DB_FILE) -> None:
        self.library = library
        self.db_file: Path = db_file
        self._players: dict[int, GuildPlayer] = {}

    def get(self, guild_id: int) -> GuildPlayer:
        if guild_id not in self._players:
            self._players[guild_id] = GuildPlayer(guild_id, self.library, db_file=self.db_file)
            log.debug("Created new GuildPlayer for guild %d", guild_id)
        return self._players[guild_id]

    def remove(self, guild_id: int) -> None:
        self._players.pop(guild_id, None)
