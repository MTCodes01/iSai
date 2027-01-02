"""
ipc.py — iSai Bot IPC Server
==============================
Provides a local HTTP API to control the bot instance from the manager.
"""

import logging
from aiohttp import web
import discord
from bot.config import IPC_PORT

log = logging.getLogger("iSai.IPC")

class IPCServer:

    def _get_text_channel(self, player, data: dict):
        text_channel_id = data.get('text_channel_id')
        if text_channel_id:
            player.text_channel_id = int(text_channel_id)
            channel = self.bot.get_channel(int(text_channel_id))
            if isinstance(channel, discord.TextChannel):
                return channel
        return None

    def __init__(self, bot: discord.ext.commands.Bot):
        self.bot = bot
        self._handlers = {
            'connect': self._cmd_connect,
            'disconnect': self._cmd_disconnect,
            'play': self._cmd_play,
            'stop': self._cmd_stop,
            'pause': self._cmd_pause,
            'resume': self._cmd_resume,
            'skip': self._cmd_skip,
            'prev': self._cmd_prev,
            'queue': self._cmd_queue,
            'nowplaying': self._cmd_nowplaying,
            'shuffle': self._cmd_shuffle,
            'loop': self._cmd_loop,
            'loopqueue': self._cmd_loopqueue,
            'autoplay': self._cmd_autoplay,
            'volume': self._cmd_volume,
            'get': self._cmd_get,
            'getplaylist': self._cmd_getplaylist,
        }
        self.app = web.Application()
        routes = [web.post(f'/{name}', self._make_http_handler(name)) for name in self._handlers]
        routes.append(web.get('/status', self.handle_status))
        self.app.add_routes(routes)
        self.runner = None

    def _make_http_handler(self, command: str):
        async def _http_handler(request: web.Request):
            data = await request.json()
            resp_data, status = await self.dispatch(command, data)
            return web.json_response(resp_data, status=status)
        return _http_handler

    async def dispatch(self, command: str, data: dict) -> tuple[dict, int]:
        handler = self._handlers.get(command)
        if not handler:
            return {'error': f'Unknown command: {command}'}, 404
        return await handler(data)

    def get_status(self) -> dict:
        status_data = {}
        for guild_id, player in self.bot.player_manager._players.items():
            if player.voice_client and player.voice_client.is_connected():
                status_data[str(guild_id)] = {
                    'vc_id': str(player.voice_client.channel.id),
                    'playing': player.voice_client.is_playing(),
                    'paused': player.voice_client.is_paused(),
                    'current': player.current.title if player.current else None,
                    'queue_length': player.queue_length,
                    'autoplay': player.autoplay,
                }
        return status_data

    async def start(self):
        if not IPC_PORT:
            return
            
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '127.0.0.1', IPC_PORT)
        await site.start()
        log.info(f"IPC Server running on http://127.0.0.1:{IPC_PORT}")

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    async def _cmd_connect(self, data: dict) -> tuple[dict, int]:
        vc_id = data.get('vc_id')
        if not vc_id:
            return {'error': 'Missing vc_id'}, 400
            
        channel = self.bot.get_channel(int(vc_id))
        if not isinstance(channel, discord.VoiceChannel):
            return {'error': 'Invalid Voice Channel ID'}, 400
            
        player = self.bot.player_manager.get(channel.guild.id)
        try:
            await player.connect(channel)
            return {'status': 'connected', 'vc_id': str(channel.id)}, 200
        except Exception as e:
            return {'error': str(e)}, 500

    async def _cmd_disconnect(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        if not guild_id:
            return {'error': 'Missing guild_id'}, 400
            
        player = self.bot.player_manager.get(int(guild_id))
        if player.voice_client and player.voice_client.is_connected():
            await player.disconnect()
            self.bot.player_manager.remove(int(guild_id))
            return {'status': 'disconnected'}, 200
        return {'status': 'not connected'}, 200

    async def _cmd_play(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        vc_id = data.get('vc_id')
        song_query = data.get('song')
        
        if not guild_id or not song_query or not vc_id:
            return {'error': 'Missing guild_id, vc_id, or song'}, 400
            
        player = self.bot.player_manager.get(int(guild_id))
        
        if not player.voice_client or not player.voice_client.is_connected():
            channel = self.bot.get_channel(int(vc_id))
            if isinstance(channel, discord.VoiceChannel):
                await player.connect(channel)
            else:
                return {'error': 'Invalid Voice Channel ID'}, 400
            
        results = self.bot.library.search(song_query)
        if not results:
            best_song = self.bot.library.get_random()
            if not best_song:
                return {'error': 'Song not found'}, 404
        else:
            best_song, _ = results[0]
        
        if player.voice_client.is_playing() or player.voice_client.is_paused():
            position = player.enqueue(best_song)
            self._get_text_channel(player, data)
            return {
                'status': 'enqueued',
                'song': best_song.title,
                'artist': best_song.artist,
                'duration': best_song.duration,
                'position': position,
            }, 200
        else:
            player.enqueue(best_song)
            await player.start(self._get_text_channel(player, data))
            return {
                'status': 'playing',
                'song': best_song.title,
                'artist': best_song.artist,
                'duration': best_song.duration,
            }, 200

    async def _cmd_stop(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        if not guild_id:
            return {'error': 'Missing guild_id'}, 400
            
        player = self.bot.player_manager.get(int(guild_id))
        await player.stop()
        return {'status': 'stopped'}, 200
        
    async def _cmd_pause(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        if player.pause():
            return {'status': 'paused'}, 200
        return {'error': 'Nothing is currently playing'}, 400

    async def _cmd_resume(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        if player.resume():
            return {'status': 'resumed'}, 200
        return {'error': 'Playback is not paused'}, 400
        
    async def _cmd_skip(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        if not player.current:
            return {'error': 'Nothing is playing'}, 400
            
        skipped = await player.skip(self._get_text_channel(player, data))
        return {
            'status': 'skipped',
            'song': skipped.title if skipped else None,
            'artist': skipped.artist if skipped else None,
        }, 200

    async def _cmd_prev(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        
        if not player.history:
            return {'error': 'No previous song in history'}, 400
            
        prev_song = await player.prev(self._get_text_channel(player, data))
        return {
            'status': 'played_prev',
            'song': prev_song.title if prev_song else None,
            'artist': prev_song.artist if prev_song else None,
        }, 200

    async def _cmd_queue(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        
        if player.current is None and player.queue_length == 0:
            return {'error': 'The queue is empty.'}, 400
            
        queue_data = [{'title': s.title, 'artist': s.artist, 'duration': s.duration} for s in player.queue]
            
        return {
            'current': {'title': player.current.title, 'artist': player.current.artist, 'duration': player.current.duration} if player.current else None,
            'queue': queue_data,
            'queue_length': player.queue_length,
            'loop_song': player.loop_song,
            'loop_queue': player.loop_queue,
            'autoplay': player.autoplay,
        }, 200

    async def _cmd_nowplaying(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        
        if player.current is None:
            return {'error': 'Nothing is playing right now.'}, 400
            
        return {
            'song': player.current.title,
            'artist': player.current.artist,
            'album': player.current.album,
            'duration': player.current.duration,
            'loop_song': player.loop_song,
            'loop_queue': player.loop_queue,
            'autoplay': player.autoplay,
            'is_playing': player.voice_client.is_playing() if player.voice_client else False,
            'queue_length': player.queue_length,
        }, 200

    async def _cmd_shuffle(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        if player.queue_length == 0:
            return {'error': 'The queue is empty.'}, 400
            
        player.shuffle_queue()
        return {'status': 'shuffled', 'count': player.queue_length}, 200

    async def _cmd_loop(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        player.loop_song = not player.loop_song
        return {'status': 'loop_toggled', 'enabled': player.loop_song}, 200

    async def _cmd_loopqueue(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        player.loop_queue = not player.loop_queue
        return {'status': 'loopqueue_toggled', 'enabled': player.loop_queue}, 200

    async def _cmd_autoplay(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        player.autoplay = not player.autoplay
        return {'status': 'autoplay_toggled', 'enabled': player.autoplay}, 200

    async def _cmd_volume(self, data: dict) -> tuple[dict, int]:
        guild_id = data.get('guild_id')
        level = data.get('level')
        
        if level is None or level < 1 or level > 100:
            return {'error': 'Volume must be between 1 and 100.'}, 400
            
        player = self.bot.player_manager.get(int(guild_id))
        player.set_volume(level / 100.0)
        return {'status': 'volume_set', 'level': level}, 200

    async def _enqueue_or_start_song(self, player, data: dict, song) -> tuple[dict, int]:
        if player.voice_client.is_playing() or player.voice_client.is_paused():
            position = player.enqueue(song)
            self._get_text_channel(player, data)
            return {
                'status': 'enqueued',
                'song': song.title,
                'artist': song.artist,
                'duration': song.duration,
                'position': position,
            }, 200
        player.enqueue(song)
        await player.start(self._get_text_channel(player, data))
        return {
            'status': 'playing',
            'song': song.title,
            'artist': song.artist,
            'duration': song.duration,
        }, 200

    async def _enqueue_playlist_songs(self, player, data: dict, songs: list) -> tuple[dict, int]:
        if not songs:
            return {'error': 'No valid songs found in the playlist.'}, 404

        for song in songs:
            player.enqueue(song)

        first_song = songs[0]
        if not (player.voice_client.is_playing() or player.voice_client.is_paused()):
            await player.start(self._get_text_channel(player, data))
            return {
                'status': 'playing_playlist',
                'count': len(songs),
                'first_song': first_song.title,
            }, 200

        self._get_text_channel(player, data)
        return {
            'status': 'enqueued_playlist',
            'count': len(songs),
            'first_song': first_song.title,
        }, 200

    @staticmethod
    def _build_yt_playlist_songs(entries: list) -> list:
        from bot.music_library import Song

        songs = []
        for info in entries:
            video_url = info.get("url")
            if not video_url and info.get("id"):
                video_url = f"https://www.youtube.com/watch?v={info['id']}"
            elif video_url and not video_url.startswith("http"):
                video_url = f"https://www.youtube.com/watch?v={info.get('id', video_url)}"

            if not video_url:
                continue

            songs.append(Song(
                path=video_url,
                title=info.get("title", "Unknown Title"),
                artist=info.get("uploader", "Unknown Artist"),
                album="Internet Playlist",
                duration=info.get("duration"),
                search_key="",
                is_stream=True,
                stream_headers=None,
                is_unresolved=True,
            ))
        return songs

    @staticmethod
    def _build_spotify_playlist_songs(meta: dict) -> list:
        from bot.music_library import Song

        album_name = meta.get("name", "Spotify Playlist")
        songs = []
        for track in meta.get("tracks", []):
            title = track["title"]
            artist = track["artist"]
            query = f"{artist} - {title}" if artist != "Unknown Artist" else title
            songs.append(Song(
                path=query,
                title=title,
                artist=artist,
                album=album_name,
                duration=track.get("duration"),
                search_key="",
                is_stream=True,
                stream_headers=None,
                is_unresolved=True,
            ))
        return songs

    async def _cmd_get(self, data: dict) -> tuple[dict, int]:
        try:
            guild_id = data.get('guild_id')
            vc_id = data.get('vc_id')
            song_query = data.get('song')

            if not guild_id or not song_query or not vc_id:
                return {'error': 'Missing guild_id, vc_id, or song'}, 400

            player = self.bot.player_manager.get(int(guild_id))

            if not player.voice_client or not player.voice_client.is_connected():
                channel = self.bot.get_channel(int(vc_id))
                if isinstance(channel, discord.VoiceChannel):
                    await player.connect(channel)
                else:
                    return {'error': 'Invalid Voice Channel ID'}, 400

            from bot.yt_stream import (
                fetch_spotify_metadata,
                is_spotify_input,
                is_youtube_playlist_url,
                search_playlist,
                search_song,
            )
            from bot.music_library import Song

            if is_spotify_input(song_query):
                meta = await fetch_spotify_metadata(song_query)
                if not meta:
                    return {'error': 'Could not extract track or playlist from that Spotify link.'}, 404
                if meta["kind"] == "track":
                    yt_query = (
                        f"{meta['artist']} - {meta['title']}"
                        if meta["artist"] != "Unknown Artist"
                        else meta["title"]
                    )
                    info = await search_song(yt_query)
                    if not info or "url" not in info:
                        return {'error': 'Could not find a playable stream for this Spotify track.'}, 404
                    song = Song(
                        path=info["url"],
                        title=meta["title"],
                        artist=meta["artist"],
                        album="Spotify",
                        duration=info.get("duration") or meta.get("duration"),
                        search_key="",
                        is_stream=True,
                        stream_headers=info.get("http_headers"),
                    )
                    return await self._enqueue_or_start_song(player, data, song)

                songs = self._build_spotify_playlist_songs(meta)
                return await self._enqueue_playlist_songs(player, data, songs)

            if is_youtube_playlist_url(song_query):
                entries = await search_playlist(song_query)
                if not entries:
                    return {'error': 'Could not fetch playlist or playlist is empty.'}, 404
                songs = self._build_yt_playlist_songs(entries)
                return await self._enqueue_playlist_songs(player, data, songs)

            info = await search_song(song_query)
            if not info or "url" not in info:
                return {'error': 'Could not find any internet streams.'}, 404

            song = Song(
                path=info["url"],
                title=info.get("title", song_query),
                artist=info.get("uploader", "Unknown Artist"),
                album="Internet Stream",
                duration=info.get("duration"),
                search_key="",
                is_stream=True,
                stream_headers=info.get("http_headers"),
            )
            return await self._enqueue_or_start_song(player, data, song)
        except Exception as e:
            import traceback
            err_msg = traceback.format_exc()
            log.error(f"Error in handle_get: {err_msg}")
            return {'error': f"Internal server error: {str(e)}", 'traceback': err_msg}, 500

    async def _cmd_getplaylist(self, data: dict) -> tuple[dict, int]:
        try:
            guild_id = data.get('guild_id')
            vc_id = data.get('vc_id')
            playlist_url = data.get('playlist_url')

            if not guild_id or not playlist_url or not vc_id:
                return {'error': 'Missing guild_id, vc_id, or playlist_url'}, 400

            player = self.bot.player_manager.get(int(guild_id))

            if not player.voice_client or not player.voice_client.is_connected():
                channel = self.bot.get_channel(int(vc_id))
                if isinstance(channel, discord.VoiceChannel):
                    await player.connect(channel)
                else:
                    return {'error': 'Invalid Voice Channel ID'}, 400

            from bot.yt_stream import fetch_spotify_metadata, is_spotify_input, search_playlist

            if is_spotify_input(playlist_url):
                meta = await fetch_spotify_metadata(playlist_url)
                if not meta or meta.get("kind") not in ("album", "playlist"):
                    return {'error': 'Could not fetch Spotify playlist/album or it is empty.'}, 404
                songs = self._build_spotify_playlist_songs(meta)
                return await self._enqueue_playlist_songs(player, data, songs)

            entries = await search_playlist(playlist_url)
            if not entries:
                return {'error': 'Could not fetch playlist or playlist is empty.'}, 404

            songs = self._build_yt_playlist_songs(entries)
            return await self._enqueue_playlist_songs(player, data, songs)
        except Exception as e:
            import traceback
            err_msg = traceback.format_exc()
            log.error(f"Error in handle_getplaylist: {err_msg}")
            return {'error': f"Internal server error: {str(e)}", 'traceback': err_msg}, 500

    async def handle_status(self, request: web.Request):
        return web.json_response({'status': 'ok', 'players': self.get_status()})
