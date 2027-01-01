"""
manager.py — iSai Bot Manager (Single-Process Multi-Bot Router)
================================================================
Runs all configured iSai Discord bot instances in a single Python process
sharing one event loop and one MusicLibrary, eliminating duplicate interpreter
memory, duplicate library caches, and localhost HTTP IPC overhead.

Usage:
    python manager.py
"""

import asyncio
import gc
import logging
import os
import sys
from typing import Dict, List, Optional

from dotenv import load_dotenv

from bot.commands import set_in_process_router
from bot.music_library import MusicLibrary

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | MANAGER  — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("Manager")


class BotInstance:
    def __init__(self, bot_id: str, token: str, is_master: bool, assigned_vc: Optional[str] = None):
        self.bot_id = bot_id
        self.token = token
        self.is_master = is_master
        self.assigned_vc = assigned_vc
        self.bot = None


class InProcessRouter:
    def __init__(self, instances: List[BotInstance]):
        self.instances = instances

    def get_all_statuses(self) -> Dict[str, dict]:
        statuses: Dict[str, dict] = {}
        for inst in self.instances:
            if inst.bot is not None:
                statuses[inst.bot_id] = inst.bot.ipc_server.get_status()
        return statuses

    def find_bot_for_vc(self, guild_id: str, vc_id: str, statuses: Dict[str, dict]) -> Optional[BotInstance]:
        for inst in self.instances:
            guild_status = statuses.get(inst.bot_id, {}).get(str(guild_id))
            if guild_status and guild_status.get('vc_id') == str(vc_id):
                return inst
        return None

    def find_any_bot_in_guild(self, guild_id: str, statuses: Dict[str, dict]) -> Optional[BotInstance]:
        for inst in self.instances:
            if str(guild_id) in statuses.get(inst.bot_id, {}):
                return inst
        return None

    def find_free_bot(self, statuses: Dict[str, dict]) -> Optional[BotInstance]:
        for inst in self.instances:
            if inst.bot is not None and not statuses.get(inst.bot_id, {}):
                return inst
        return None

    async def dispatch(self, command: str, data: dict) -> tuple[dict, int]:
        guild_id = str(data.get('guild_id'))
        vc_id = str(data.get('vc_id')) if data.get('vc_id') else None

        statuses = self.get_all_statuses()
        target_bot = self.find_bot_for_vc(guild_id, vc_id, statuses) if vc_id else None

        if command in ('play', 'connect', 'get', 'getplaylist'):
            if not target_bot:
                target_bot = self.find_free_bot(statuses)
                if not target_bot:
                    return {
                        'error': 'No free instances available. Please mention <@863835017000386630> and ask to add more bots for music!'
                    }, 503
        elif not target_bot:
            target_bot = self.find_any_bot_in_guild(guild_id, statuses)

        if not target_bot or target_bot.bot is None:
            return {'error': 'Nothing is playing in this server.'}, 404

        resp_data, status = await target_bot.bot.ipc_server.dispatch(command, data)
        if isinstance(resp_data, dict):
            resp_data['assigned_bot'] = target_bot.bot_id
        return resp_data, status


async def _run_instance(inst: BotInstance, shared_library: MusicLibrary) -> None:
    from bot.bot import IsSaiBot

    while True:
        bot = IsSaiBot(
            bot_id=inst.bot_id,
            is_master=inst.is_master,
            library=shared_library,
        )
        inst.bot = bot
        log.info("Starting bot %s (Master: %s)", inst.bot_id, inst.is_master)
        try:
            await bot.start(inst.token)
        except asyncio.CancelledError:
            await bot.close()
            raise
        except Exception as exc:
            log.error("Bot %s exited with error: %s. Restarting in 5s...", inst.bot_id, exc)
            try:
                await bot.close()
            except Exception:
                pass
            await asyncio.sleep(5)


async def async_main() -> None:
    load_dotenv()

    instances: List[BotInstance] = []
    for key, value in os.environ.items():
        if key.startswith("BOT_TOKEN_") and value:
            suffix = key[len("BOT_TOKEN_"):]
            assigned_vc = os.environ.get(f"ASSIGNED_VC_{suffix}")
            bot_id = f"BOT-{suffix}"
            is_master = (suffix == "1")
            instances.append(BotInstance(bot_id, value, is_master, assigned_vc))

    if not instances:
        log.critical("No bot tokens found. Set BOT_TOKEN_1, BOT_TOKEN_2, etc. in .env")
        sys.exit(1)

    if not any(i.is_master for i in instances):
        instances[0].is_master = True

    log.info("Found %d bot configuration(s). Running in single-process mode.", len(instances))

    # Scan music library once and share it across all bot instances
    shared_library = MusicLibrary()
    loop = asyncio.get_running_loop()
    count = await loop.run_in_executor(None, shared_library.scan)
    log.info("Shared music library ready: %d songs indexed.", count)
    gc.collect()

    router = InProcessRouter(instances)
    set_in_process_router(router)

    tasks = [asyncio.create_task(_run_instance(inst, shared_library)) for inst in instances]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        log.info("Shutdown requested.")


if __name__ == "__main__":
    main()
