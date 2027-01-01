"""
commands.py — iSai Bot Slash Commands
=======================================
Defines all user-facing slash commands as a discord.py Cog.

In the Master-Worker architecture, the Master bot registers these commands.
It processes local queries (search, playlist) and proxies playback commands
(play, skip, pause) to the Central Manager API.
"""

import logging
from typing import Optional
import aiohttp

import discord
from discord import app_commands
from discord.ext import commands

from bot.music_library import MusicLibrary, Song
from bot.player import PlayerManager
from bot.config import TOP_SEARCH_RESULTS, MANAGER_PORT
from bot.utils import (
    make_embed,
    error_embed,
    success_embed,
    format_duration,
    EMBED_COLOR,
)

log = logging.getLogger("iSai.commands")


def _get_voice_channel(ctx: commands.Context) -> Optional[discord.VoiceChannel]:
    """Return the voice channel the interaction author is currently in."""
    member = ctx.author
    if isinstance(member, discord.Member) and member.voice and member.voice.channel:
        channel = member.voice.channel
        if isinstance(channel, discord.VoiceChannel):
            return channel
    return None


_in_process_router = None


def set_in_process_router(router) -> None:
    """Register an in-process manager router to avoid HTTP IPC overhead."""
    global _in_process_router
    _in_process_router = router


async def _send_to_manager(command: str, payload: dict) -> tuple[dict, int]:
    payload['command'] = command
    if _in_process_router is not None:
        return await _in_process_router.dispatch(command, payload)

    url = f"http://127.0.0.1:{MANAGER_PORT}/api/command"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, timeout=30) as resp:
                return await resp.json(), resp.status
    except Exception as e:
        return {'error': str(e)}, 500


class PlaylistPagination(discord.ui.View):
    def __init__(self, songs: list[Song]):
        super().__init__(timeout=180)
        self.songs = songs
        self.current_page = 0
        self.max_page = max(0, (len(songs) - 1) // 10)
        self.update_buttons()

    def format_page(self) -> discord.Embed:
        start = self.current_page * 10
        end = start + 10
        page_songs = self.songs[start:end]
        
        description = ""
        for i, song in enumerate(page_songs, start=start + 1):
            description += f"`{i}.` **{song.title}** — *{song.artist}*\n"
            
        embed = discord.Embed(
            title=f"🎵 Library Playlist ({len(self.songs)} songs)",
            description=description,
            color=EMBED_COLOR
        )
        embed.set_footer(text=f"Page {self.current_page + 1}/{self.max_page + 1}")
        return embed

    def update_buttons(self):
        self.prev_button.disabled = self.current_page == 0
        self.next_button.disabled = self.current_page == self.max_page

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.primary)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page -= 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.format_page(), view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.primary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page += 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.format_page(), view=self)




class QueuePagination(discord.ui.View):
    def __init__(self, data: dict, guild_id: int, vc_id: Optional[int]):
        super().__init__(timeout=180)
        self.data = data
        self.guild_id = guild_id
        self.vc_id = vc_id
        
        self.queue_items = data.get('queue', [])
        self.current_page = 0
        self.max_page = max(0, (len(self.queue_items) - 1) // 10)
        self.update_buttons()

    def format_page(self) -> discord.Embed:
        lines = []
        if self.data.get('current'):
            curr = self.data['current']
            status_icon = "🔂" if self.data.get('loop_song') else "▶️"
            lines.append(f"{status_icon} **Now Playing:** {curr.get('title')} — *{curr.get('artist')}* `[{format_duration(curr.get('duration'))}]`")
            
        if self.queue_items:
            lines.append("")
            lines.append("**Up Next:**")
            
            start = self.current_page * 10
            end = start + 10
            page_items = self.queue_items[start:end]
            
            for i, q in enumerate(page_items, start=start + 1):
                lines.append(f"`{i}.` **{q.get('title')}** — *{q.get('artist')}* `[{format_duration(q.get('duration'))}]`")
                
        footer_parts = []
        if self.data.get('loop_song'): footer_parts.append("🔂 Looping current song")
        if self.data.get('loop_queue'): footer_parts.append("🔁 Looping queue")
        if self.data.get('autoplay'): footer_parts.append("📻 Autoplay enabled")
        
        embed = make_embed(
            title=f"📋 Queue — {self.data.get('queue_length', 0)} song(s) pending",
            description="\n".join(lines) if lines else "Queue is empty.",
        )
        if footer_parts:
            embed.set_footer(text="  •  ".join(footer_parts))
        
        if self.max_page > 0:
            if embed.footer and embed.footer.text:
                embed.set_footer(text=f"{embed.footer.text}  |  Page {self.current_page + 1}/{self.max_page + 1}")
            else:
                embed.set_footer(text=f"Page {self.current_page + 1}/{self.max_page + 1}")
                
        return embed

    def update_buttons(self):
        self.prev_button.disabled = self.current_page == 0
        self.next_button.disabled = self.current_page == self.max_page

    @discord.ui.button(label="Previous Page", style=discord.ButtonStyle.primary)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page -= 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.format_page(), view=self)

    @discord.ui.button(label="Next Page", style=discord.ButtonStyle.primary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page += 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.format_page(), view=self)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary, emoji="🔄")
    async def refresh_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        data, status = await _send_to_manager("queue", {"guild_id": self.guild_id, "vc_id": self.vc_id})
        if status == 200:
            self.data = data
            self.queue_items = data.get('queue', [])
            self.max_page = max(0, (len(self.queue_items) - 1) // 10)
            self.current_page = min(self.current_page, self.max_page)
            self.update_buttons()
            await interaction.response.edit_message(embed=self.format_page(), view=self)
        else:
            await interaction.response.send_message(embed=error_embed("Failed to refresh queue."), ephemeral=True)


class PlayerControls(discord.ui.View):
    def __init__(self, guild_id: int, vc_id: Optional[int]):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.vc_id = vc_id

    async def _send(self, interaction: discord.Interaction, command: str, success_msg: str = ""):
        await interaction.response.defer()
        payload = {"guild_id": self.guild_id, "vc_id": self.vc_id}
        data, status = await _send_to_manager(command, payload)
        
        if status != 200:
            await interaction.followup.send(embed=error_embed(data.get('error', 'Action failed.')), ephemeral=True)
        else:
            msg = success_msg or f"Action '{command}' successful."
            if command == "skip" and data.get("song"):
                msg = f"⏭️ Skipped to **{data['song']}**"
            elif command == "prev" and data.get("song"):
                msg = f"⏮️ Playing previous: **{data['song']}**"
            elif command == "loopqueue":
                msg = "🔁 Queue Loop enabled" if data.get('enabled') else "🔁 Queue Loop disabled"
            elif command == "autoplay":
                msg = "📻 Autoplay enabled" if data.get('enabled') else "📻 Autoplay disabled"
            await interaction.followup.send(embed=success_embed(msg))

    @discord.ui.button(label="Play/Pause", style=discord.ButtonStyle.primary, emoji="⏯️")
    async def play_pause(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        payload = {"guild_id": self.guild_id, "vc_id": self.vc_id}
        data, status = await _send_to_manager("pause", payload)
        if status == 200:
            await interaction.followup.send(embed=success_embed("⏸️ Paused"))
            return
            
        data, status = await _send_to_manager("resume", payload)
        if status == 200:
            await interaction.followup.send(embed=success_embed("▶️ Resumed"))
            return
            
        await interaction.followup.send(embed=error_embed("Failed to play/pause."), ephemeral=True)

    @discord.ui.button(label="Prev", style=discord.ButtonStyle.secondary, emoji="⏮️")
    async def prev_song(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._send(interaction, "prev")

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary, emoji="⏭️")
    async def skip_song(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._send(interaction, "skip")

    @discord.ui.button(label="Loop Q", style=discord.ButtonStyle.secondary, emoji="🔁")
    async def loop_queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._send(interaction, "loopqueue")
        
    @discord.ui.button(label="Autoplay", style=discord.ButtonStyle.secondary, emoji="📻")
    async def autoplay(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._send(interaction, "autoplay")

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, emoji="⏹️")
    async def stop_player(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._send(interaction, "stop", success_msg="⏹️ Stopped playback and cleared queue.")


class MusicCog(commands.Cog):
    def __init__(self, bot: commands.Bot, library: MusicLibrary, manager: PlayerManager) -> None:
        self.bot = bot
        self.library = library
        self.manager = manager

    @commands.hybrid_command(name="play", description="Search and play a song from the local library.")
    @app_commands.describe(song="Song name, artist, or any search term.")
    async def play(self, ctx: commands.Context, *, song: str) -> None:
        await ctx.defer()

        vc = _get_voice_channel(ctx)
        if vc is None:
            await ctx.send(embed=error_embed("You must be in a voice channel to use this command."))
            return

        payload = {
            "guild_id": (ctx.guild.id if ctx.guild else None),
            "vc_id": vc.id, "text_channel_id": ctx.channel.id,
            "song": song
        }
        
        data, status = await _send_to_manager("play", payload)
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Unknown error occurred')))
            return
            
        bot_assigned = data.get('assigned_bot', 'Unknown Bot')
        
        if data.get('status') == 'enqueued':
            embed = make_embed(
                title="➕ Added to Queue",
                description=f"**{data.get('song')}**",
                fields=[
                    ("Artist", data.get('artist', 'Unknown'), True),
                ],
            )
            embed.set_footer(text=f"Position in queue: {data.get('position', '?')}")
            await ctx.send(embed=embed)
        else:
            embed = make_embed(
                title="▶️ Starting Playback...",
                description=f"**{data.get('song')}**",
                fields=[
                    ("Artist", data.get('artist', 'Unknown'), True),
                ],
            )
            await ctx.send(embed=embed)

    @commands.hybrid_command(name="random", description="Play a random song from the library.")
    async def random(self, ctx: commands.Context) -> None:
        await ctx.defer()

        vc = _get_voice_channel(ctx)
        if vc is None:
            await ctx.send(embed=error_embed("You must be in a voice channel to use this command."))
            return

        # Passing "random" as query, since the IPC falls back to random if not found
        payload = {
            "guild_id": (ctx.guild.id if ctx.guild else None),
            "vc_id": vc.id, "text_channel_id": ctx.channel.id,
            "song": "random_fallback_query_12345" 
        }
        
        data, status = await _send_to_manager("play", payload)
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Unknown error occurred')))
            return
            
        bot_assigned = data.get('assigned_bot', 'Unknown Bot')
        
        embed = make_embed(
            title="🎲 Random Song",
            description=f"**{data.get('song')}**",
            fields=[
                ("Artist", data.get('artist', 'Unknown'), True),
            ],
        )
        embed.set_footer(text=f"Handled by {bot_assigned}")
        await ctx.send(embed=embed, view=PlayerControls((ctx.guild.id if ctx.guild else None), vc.id if vc else None))


    @commands.hybrid_command(name="prev", description="Play the previous song.")
    async def prev(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("prev", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'No previous song.')))
            return
            
        embed = success_embed(
            title="⏮️ Playing Previous",
            description=f"**{data.get('song')}** — *{data.get('artist')}*" if data.get('song') else "Playing previous track.",
        )
        await ctx.send(embed=embed, view=PlayerControls((ctx.guild.id if ctx.guild else None), vc.id if vc else None))

    @commands.hybrid_command(name="skip", description="Skip the current song.")
    async def skip(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("skip", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Nothing is playing.')))
            return
            
        embed = success_embed(
            title="⏭️ Skipped",
            description=f"**{data.get('song')}** — *{data.get('artist')}*" if data.get('song') else "Track skipped.",
        )
        await ctx.send(embed=embed, view=PlayerControls((ctx.guild.id if ctx.guild else None), vc.id if vc else None))

    @commands.hybrid_command(name="pause", description="Pause playback.")
    async def pause(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("pause", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Failed to pause.')))
            return
            
        await ctx.send(embed=success_embed("⏸️ Paused", "Use `/resume` to continue."))

    @commands.hybrid_command(name="resume", description="Resume paused playback.")
    async def resume(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("resume", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Failed to resume.')))
            return
            
        await ctx.send(embed=success_embed("▶️ Resumed"))

    @commands.hybrid_command(name="stop", description="Stop playback and clear the queue.")
    async def stop(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("stop", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Failed to stop.')))
            return
            
        await ctx.send(embed=success_embed("⏹️ Stopped", "Queue cleared."))

    @commands.hybrid_command(name="disconnect", description="Disconnect the bot from the voice channel.")
    async def disconnect(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("disconnect", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Failed to disconnect.')))
            return
            
        await ctx.send(embed=success_embed("👋 Disconnected", "Goodbye!"))

    @commands.hybrid_command(name="queue", description="Show the current queue.")
    async def queue(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("queue", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'The queue is empty.')))
            return
            
        view = QueuePagination(data, (ctx.guild.id if ctx.guild else None), vc.id if vc else None)
        await ctx.send(embed=view.format_page(), view=view)

    @commands.hybrid_command(name="nowplaying", description="Show information about the current song.")
    async def nowplaying(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("nowplaying", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=make_embed(title="🎵 Now Playing", description="Nothing is playing right now. Use `/play` to start!"))
            return
            
        fields = [
            ("Artist", data.get('artist', 'Unknown'), True),
            ("Duration", format_duration(data.get('duration', 0)), True),
        ]
        if data.get('album') and data.get('album') != 'Unknown Album':
            fields.append(("Album", data.get('album'), True))
            
        loop_state = []
        if data.get('loop_song'): loop_state.append("🔂 Song Loop")
        if data.get('loop_queue'): loop_state.append("🔁 Queue Loop")
        if data.get('autoplay'): loop_state.append("📻 Autoplay")
        if loop_state: fields.append(("Features", "  •  ".join(loop_state), False))
        
        vc_status = "▶️ Playing" if data.get('is_playing') else "⏸️ Paused"
        fields.append(("Status", vc_status, True))
        fields.append(("Queue", f"{data.get('queue_length', 0)} song(s) pending", True))
        
        embed = make_embed(
            title="🎵 Now Playing",
            description=f"**{data.get('song')}**",
            fields=fields,
        )
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="shuffle", description="Shuffle the current queue.")
    async def shuffle(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("shuffle", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'The queue is empty.')))
            return
            
        await ctx.send(embed=success_embed("🔀 Queue Shuffled", f"{data.get('count')} songs reordered."))

    @commands.hybrid_command(name="loop", description="Toggle looping of the current song.")
    async def loop(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("loop", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Failed to toggle loop.')))
            return
            
        state = "enabled 🔂" if data.get('enabled') else "disabled"
        await ctx.send(embed=success_embed(f"🔂 Song Loop {state.title()}", f"The current song will {'repeat indefinitely' if data.get('enabled') else 'not repeat'}."))

    @commands.hybrid_command(name="loopqueue", description="Toggle looping of the entire queue.")
    async def loopqueue(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("loopqueue", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Failed to toggle loop.')))
            return
            
        state = "enabled 🔁" if data.get('enabled') else "disabled"
        await ctx.send(embed=success_embed(f"🔁 Queue Loop {state.title()}", f"Songs will {'be re-added to the queue after playing' if data.get('enabled') else 'not repeat'}."))

    @commands.hybrid_command(name="autoplay", description="Toggle autoplay to automatically play similar songs when the queue ends.")
    async def autoplay(self, ctx: commands.Context) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("autoplay", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Failed to toggle autoplay.')))
            return
            
        state = "enabled 📻" if data.get('enabled') else "disabled"
        await ctx.send(embed=success_embed(f"📻 Autoplay {state.title()}", f"The bot will {'now play similar songs when the queue ends' if data.get('enabled') else 'stop playing when the queue ends'}."))

    @commands.hybrid_command(name="volume", description="Set the playback volume.")
    @app_commands.describe(level="Volume level from 1 to 100")
    async def volume(self, ctx: commands.Context, level: int) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        data, status = await _send_to_manager("volume", {"guild_id": (ctx.guild.id if ctx.guild else None), "vc_id": vc.id if vc else None, "text_channel_id": ctx.channel.id if vc else None, "level": level})
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Volume must be between 1 and 100.')))
            return
            
        await ctx.send(embed=success_embed("🔊 Volume Changed", f"Volume set to **{level}%**."))

    @commands.hybrid_command(name="get", description="Play a song or playlist from a name or YouTube/YouTube Music/Spotify link.")
    @app_commands.describe(song_name="Song name or YouTube / YouTube Music / Spotify link.")
    async def get_song(self, ctx: commands.Context, *, song_name: str) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        if vc is None:
            await ctx.send(embed=error_embed("You must be in a voice channel to use this command."))
            return

        payload = {
            "guild_id": (ctx.guild.id if ctx.guild else None),
            "vc_id": vc.id, "text_channel_id": ctx.channel.id,
            "song": song_name
        }
        
        data, status = await _send_to_manager("get", payload)
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Unknown error occurred')))
            return
            
        bot_assigned = data.get('assigned_bot', 'Unknown Bot')
        resp_status = data.get('status')

        if resp_status == 'enqueued_playlist':
            embed = make_embed(
                title="➕ Added Playlist to Queue",
                description=f"Added **{data.get('count')}** songs.",
                fields=[("First Song", data.get('first_song', 'Unknown'), True)],
            )
        elif resp_status == 'playing_playlist':
            embed = make_embed(
                title="▶️ Starting Playlist...",
                description=f"Added **{data.get('count')}** songs.",
                fields=[("First Song", data.get('first_song', 'Unknown'), True)],
            )
        elif resp_status == 'enqueued':
            embed = make_embed(
                title="➕ Added to Queue (Internet)",
                description=f"**{data.get('song')}**",
                fields=[
                    ("Artist", data.get('artist', 'Unknown'), True),
                    ("Position in Queue", str(data.get('position', '?')), True),
                ],
            )
        else:
            embed = make_embed(
                title="▶️ Starting Playback (Internet)...",
                description=f"**{data.get('song')}**",
                fields=[("Artist", data.get('artist', 'Unknown'), True)]
            )
            
        embed.set_footer(text=f"Handled by {bot_assigned}")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="getplaylist", description="Add all songs from a YouTube playlist to the queue.")
    @app_commands.describe(playlist_url="YouTube playlist link.")
    async def getplaylist(self, ctx: commands.Context, playlist_url: str) -> None:
        await ctx.defer()
        vc = _get_voice_channel(ctx)
        if vc is None:
            await ctx.send(embed=error_embed("You must be in a voice channel to use this command."))
            return

        payload = {
            "guild_id": (ctx.guild.id if ctx.guild else None),
            "vc_id": vc.id, "text_channel_id": ctx.channel.id,
            "playlist_url": playlist_url
        }
        
        data, status = await _send_to_manager("getplaylist", payload)
        
        if status != 200:
            await ctx.send(embed=error_embed(data.get('error', 'Unknown error occurred')))
            return
            
        bot_assigned = data.get('assigned_bot', 'Unknown Bot')
        
        if data.get('status') == 'enqueued_playlist':
            embed = make_embed(
                title="➕ Added Playlist to Queue",
                description=f"Added **{data.get('count')}** songs.",
                fields=[
                    ("First Song", data.get('first_song', 'Unknown'), True),
                ],
            )
        else:
            embed = make_embed(
                title="▶️ Starting Playlist...",
                description=f"Added **{data.get('count')}** songs.",
                fields=[("First Song", data.get('first_song', 'Unknown'), True)]
            )
            
        embed.set_footer(text=f"Handled by {bot_assigned}")
        await ctx.send(embed=embed)

    # Local querying commands that do not need routing
    @commands.hybrid_command(name="search", description="Search the library and show the top matches.")
    @app_commands.describe(query="Search term (song title, artist, or both).")
    async def search(self, ctx: commands.Context, *, query: str) -> None:
        await ctx.defer()

        results = self.library.search(query, limit=TOP_SEARCH_RESULTS)
        if not results:
            await ctx.send(embed=error_embed(f"No results found for **{query}**."))
            return

        lines = [
            f"`{i+1}.` **{s.title}** — *{s.artist}* `[{format_duration(s.duration)}]` *(score: {sc:.0f})*"
            for i, (s, sc) in enumerate(results)
        ]
        embed = make_embed(
            title=f"🔍 Search Results for \"{query}\"",
            description="\n".join(lines),
        )
        embed.set_footer(text=f"🎵 iSai Music Bot  •  {len(results)} results found")
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="playlist", description="View all available songs in the library.")
    async def playlist(self, ctx: commands.Context) -> None:
        songs = self.library._songs
        if not songs:
            await ctx.send(embed=error_embed("No songs available in the library."))
            return
            
        view = PlaylistPagination(songs)
        await ctx.send(embed=view.format_page(), view=view)  # NOREPLACE

    @commands.hybrid_command(name="help", description="Show all available iSai commands.")
    async def help(self, ctx: commands.Context) -> None:
        await ctx.defer()

        commands_info = [
            ("▶️ /play `<song>`", "Search and play a song (fuzzy search)"),
            ("🔍 /search `<query>`", "Show top 10 matching songs"),
            ("🎲 /random", "Play a random song"),
            ("📋 /queue", "Show the current queue"),
            ("⏭️ /skip", "Skip the current song"),
            ("⏸️ /pause", "Pause playback"),
            ("▶️ /resume", "Resume paused playback"),
            ("⏹️ /stop", "Stop playback and clear queue"),
            ("👋 /disconnect", "Disconnect from voice channel"),
            ("🎵 /nowplaying", "Show current song details"),
            ("🔀 /shuffle", "Shuffle the queue"),
            ("🔂 /loop", "Toggle single-song loop"),
            ("🔁 /loopqueue", "Toggle full-queue loop"),
            ("📻 /autoplay", "Toggle playing similar songs when the queue ends"),
            ("🎶 /playlist", "View all available songs in the library"),
            ("🔊 /volume", "Control the playback volume"),
            ("🌐 /get `<song>`", "Search and play any song from the internet"),
            ("🎶 /getplaylist `<url>`", "Add all songs from a YouTube playlist to the queue"),
            ("❓ /help", "Show this message"),
        ]

        lines = [f"**{cmd}** — {desc}" for cmd, desc in commands_info]

        embed = make_embed(
            title="❓ iSai Help — All Commands",
            description="\n".join(lines),
        )
        embed.add_field(
            name="📁 Library Stats",
            value=f"**{self.library.count}** songs indexed",
            inline=False,
        )
        await ctx.send(embed=embed)
