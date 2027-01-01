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
        self.app = web.Application()
        self.app.add_routes([
            web.post('/connect', self.handle_connect),
            web.post('/disconnect', self.handle_disconnect),
            web.post('/play', self.handle_play),
            web.post('/stop', self.handle_stop),
            web.post('/pause', self.handle_pause),
            web.post('/resume', self.handle_resume),
            web.post('/skip', self.handle_skip),
            web.post('/prev', self.handle_prev),
            web.post('/queue', self.handle_queue),
            web.post('/nowplaying', self.handle_nowplaying),
            web.post('/shuffle', self.handle_shuffle),
            web.post('/loop', self.handle_loop),
            web.post('/loopqueue', self.handle_loopqueue),
            web.post('/autoplay', self.handle_autoplay),
            web.post('/volume', self.handle_volume),
            web.post('/get', self.handle_get),
            web.post('/getplaylist', self.handle_getplaylist),
            web.get('/status', self.handle_status),
        ])
        self.runner = None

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

    async def handle_connect(self, request: web.Request):
        data = await request.json()
        vc_id = data.get('vc_id')
        if not vc_id:
            return web.json_response({'error': 'Missing vc_id'}, status=400)
            
        channel = self.bot.get_channel(int(vc_id))
        if not isinstance(channel, discord.VoiceChannel):
            return web.json_response({'error': 'Invalid Voice Channel ID'}, status=400)
            
        player = self.bot.player_manager.get(channel.guild.id)
        try:
            await player.connect(channel)
            return web.json_response({'status': 'connected', 'vc_id': str(channel.id)})
        except Exception as e:
            return web.json_response({'error': str(e)}, status=500)

    async def handle_disconnect(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        if not guild_id:
            return web.json_response({'error': 'Missing guild_id'}, status=400)
            
        player = self.bot.player_manager.get(int(guild_id))
        if player.voice_client and player.voice_client.is_connected():
            await player.disconnect()
            return web.json_response({'status': 'disconnected'})
        return web.json_response({'status': 'not connected'})

    async def handle_play(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        vc_id = data.get('vc_id')
        song_query = data.get('song')
        
        if not guild_id or not song_query or not vc_id:
            return web.json_response({'error': 'Missing guild_id, vc_id, or song'}, status=400)
            
        player = self.bot.player_manager.get(int(guild_id))
        
        if not player.voice_client or not player.voice_client.is_connected():
            channel = self.bot.get_channel(int(vc_id))
            if isinstance(channel, discord.VoiceChannel):
                await player.connect(channel)
            else:
                return web.json_response({'error': 'Invalid Voice Channel ID'}, status=400)
            
        results = self.bot.library.search(song_query)
        if not results:
            # Fallback to random if no exact match (as per original logic)
            best_song = self.bot.library.get_random()
            if not best_song:
                return web.json_response({'error': 'Song not found'}, status=404)
        else:
            best_song, _ = results[0]
        
        if player.voice_client.is_playing() or player.voice_client.is_paused():
            position = player.enqueue(best_song)
            self._get_text_channel(player, data)
            return web.json_response({
                'status': 'enqueued', 
                'song': best_song.title, 
                'artist': best_song.artist, 
                'duration': best_song.duration,
                'position': position
            })
        else:
            player.enqueue(best_song)
            await player.start(self._get_text_channel(player, data))
            return web.json_response({
                'status': 'playing', 
                'song': best_song.title,
                'artist': best_song.artist, 
                'duration': best_song.duration
            })

    async def handle_stop(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        if not guild_id:
            return web.json_response({'error': 'Missing guild_id'}, status=400)
            
        player = self.bot.player_manager.get(int(guild_id))
        await player.stop()
        return web.json_response({'status': 'stopped'})
        
    async def handle_pause(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        if player.pause():
            return web.json_response({'status': 'paused'})
        return web.json_response({'error': 'Nothing is currently playing'}, status=400)

    async def handle_resume(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        if player.resume():
            return web.json_response({'status': 'resumed'})
        return web.json_response({'error': 'Playback is not paused'}, status=400)
        
    async def handle_skip(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        if not player.current:
            return web.json_response({'error': 'Nothing is playing'}, status=400)
            
        skipped = await player.skip(self._get_text_channel(player, data))
        return web.json_response({
            'status': 'skipped', 
            'song': skipped.title if skipped else None,
            'artist': skipped.artist if skipped else None
        })

    async def handle_prev(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        
        if not player.history:
            return web.json_response({'error': 'No previous song in history'}, status=400)
            
        prev_song = await player.prev(self._get_text_channel(player, data))
        return web.json_response({
            'status': 'played_prev', 
            'song': prev_song.title if prev_song else None,
            'artist': prev_song.artist if prev_song else None
        })

    async def handle_queue(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        
        if player.current is None and player.queue_length == 0:
            return web.json_response({'error': 'The queue is empty.'}, status=400)
            
        queue_data = []
        for s in list(player.queue):
            queue_data.append({'title': s.title, 'artist': s.artist, 'duration': s.duration})
            
        return web.json_response({
            'current': {'title': player.current.title, 'artist': player.current.artist, 'duration': player.current.duration} if player.current else None,
            'queue': queue_data,
            'queue_length': player.queue_length,
            'loop_song': player.loop_song,
            'loop_queue': player.loop_queue,
            'autoplay': player.autoplay
        })

    async def handle_nowplaying(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        
        if player.current is None:
            return web.json_response({'error': 'Nothing is playing right now.'}, status=400)
            
        return web.json_response({
            'song': player.current.title,
            'artist': player.current.artist,
            'album': player.current.album,
            'duration': player.current.duration,
            'loop_song': player.loop_song,
            'loop_queue': player.loop_queue,
            'autoplay': player.autoplay,
            'is_playing': player.voice_client.is_playing() if player.voice_client else False,
            'queue_length': player.queue_length
        })

    async def handle_shuffle(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        if player.queue_length == 0:
            return web.json_response({'error': 'The queue is empty.'}, status=400)
            
        player.shuffle_queue()
        return web.json_response({'status': 'shuffled', 'count': player.queue_length})

    async def handle_loop(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        player.loop_song = not player.loop_song
        return web.json_response({'status': 'loop_toggled', 'enabled': player.loop_song})

    async def handle_loopqueue(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        player.loop_queue = not player.loop_queue
        return web.json_response({'status': 'loopqueue_toggled', 'enabled': player.loop_queue})

    async def handle_autoplay(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        player = self.bot.player_manager.get(int(guild_id))
        player.autoplay = not player.autoplay
        return web.json_response({'status': 'autoplay_toggled', 'enabled': player.autoplay})

    async def handle_volume(self, request: web.Request):
        data = await request.json()
        guild_id = data.get('guild_id')
        level = data.get('level')
        
        if level is None or level < 1 or level > 100:
            return web.json_response({'error': 'Volume must be between 1 and 100.'}, status=400)
            
        player = self.bot.player_manager.get(int(guild_id))
        player.set_volume(level / 100.0)
        return web.json_response({'status': 'volume_set', 'level': level})

    async def _enqueue_or_start_song(self, player, data: dict, song) -> web.Response:
        if player.voice_client.is_playing() or player.voice_client.is_paused():
            position = player.enqueue(song)
            self._get_text_channel(player, data)
            return web.json_response({
                'status': 'enqueued',
                'song': song.title,
                'artist': song.artist,
                'duration': song.duration,
                'position': position,
            })
        player.enqueue(song)
        await player.start(self._get_text_channel(player, data))
        return web.json_response({
            'status': 'playing',
            'song': song.title,
            'artist': song.artist,
            'duration': song.duration,
        })

    async def _enqueue_playlist_songs(self, player, data: dict, songs: list) -> web.Response:
        if not songs:
            return web.json_response({'error': 'No valid songs found in the playlist.'}, status=404)

        for song in songs:
            player.enqueue(song)

        first_song = songs[0]
        if player.current is None and not (player.voice_client.is_playing() or player.voice_client.is_paused()):
            await player.start(self._get_text_channel(player, data))
            return web.json_response({
                'status': 'playing_playlist',
                'count': len(songs),
                'first_song': first_song.title,
            })

        self._get_text_channel(player, data)
        return web.json_response({
            'status': 'enqueued_playlist',
            'count': len(songs),
            'first_song': first_song.title,
        })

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

    async def handle_get(self, request: web.Request):
        try:
            data = await request.json()
            guild_id = data.get('guild_id')
            vc_id = data.get('vc_id')
            song_query = data.get('song')

            if not guild_id or not song_query or not vc_id:
                return web.json_response({'error': 'Missing guild_id, vc_id, or song'}, status=400)

            player = self.bot.player_manager.get(int(guild_id))

            if not player.voice_client or not player.voice_client.is_connected():
                channel = self.bot.get_channel(int(vc_id))
                if isinstance(channel, discord.VoiceChannel):
                    await player.connect(channel)
                else:
                    return web.json_response({'error': 'Invalid Voice Channel ID'}, status=400)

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
                    return web.json_response(
                        {'error': 'Could not extract track or playlist from that Spotify link.'},
                        status=404,
                    )
                if meta["kind"] == "track":
                    yt_query = (
                        f"{meta['artist']} - {meta['title']}"
                        if meta["artist"] != "Unknown Artist"
                        else meta["title"]
                    )
                    info = await search_song(yt_query)
                    if not info or "url" not in info:
                        return web.json_response(
                            {'error': 'Could not find a playable stream for this Spotify track.'},
                            status=404,
                        )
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
                    return web.json_response(
                        {'error': 'Could not fetch playlist or playlist is empty.'},
                        status=404,
                    )
                songs = self._build_yt_playlist_songs(entries)
                return await self._enqueue_playlist_songs(player, data, songs)

            info = await search_song(song_query)
            if not info or "url" not in info:
                return web.json_response({'error': 'Could not find any internet streams.'}, status=404)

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
            return web.json_response({'error': f"Internal server error: {str(e)}", 'traceback': err_msg}, status=500)

    async def handle_getplaylist(self, request: web.Request):
        try:
            data = await request.json()
            guild_id = data.get('guild_id')
            vc_id = data.get('vc_id')
            playlist_url = data.get('playlist_url')

            if not guild_id or not playlist_url or not vc_id:
                return web.json_response({'error': 'Missing guild_id, vc_id, or playlist_url'}, status=400)

            player = self.bot.player_manager.get(int(guild_id))

            if not player.voice_client or not player.voice_client.is_connected():
                channel = self.bot.get_channel(int(vc_id))
                if isinstance(channel, discord.VoiceChannel):
                    await player.connect(channel)
                else:
                    return web.json_response({'error': 'Invalid Voice Channel ID'}, status=400)

            from bot.yt_stream import fetch_spotify_metadata, is_spotify_input, search_playlist

            if is_spotify_input(playlist_url):
                meta = await fetch_spotify_metadata(playlist_url)
                if not meta or meta.get("kind") not in ("album", "playlist"):
                    return web.json_response(
                        {'error': 'Could not fetch Spotify playlist/album or it is empty.'},
                        status=404,
                    )
                songs = self._build_spotify_playlist_songs(meta)
                return await self._enqueue_playlist_songs(player, data, songs)

            entries = await search_playlist(playlist_url)
            if not entries:
                return web.json_response({'error': 'Could not fetch playlist or playlist is empty.'}, status=404)

            songs = self._build_yt_playlist_songs(entries)
            return await self._enqueue_playlist_songs(player, data, songs)
        except Exception as e:
            import traceback
            err_msg = traceback.format_exc()
            log.error(f"Error in handle_getplaylist: {err_msg}")
            return web.json_response({'error': f"Internal server error: {str(e)}", 'traceback': err_msg}, status=500)


    async def handle_status(self, request: web.Request):
        status_data = {}
        for guild_id, player in self.bot.player_manager._players.items():
            if player.voice_client and player.voice_client.is_connected():
                status_data[str(guild_id)] = {
                    'vc_id': str(player.voice_client.channel.id),
                    'playing': player.voice_client.is_playing(),
                    'paused': player.voice_client.is_paused(),
                    'current': player.current.title if player.current else None,
                    'queue_length': player.queue_length,
                    'autoplay': player.autoplay
                }
        return web.json_response({'status': 'ok', 'players': status_data})
