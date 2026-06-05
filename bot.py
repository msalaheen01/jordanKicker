"""
Discord bot: disconnect a configured user from voice if they are the only
member in that channel for ALONE_THRESHOLD_MINUTES continuously.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
import discord
from discord.ext import tasks

import config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("alone_disconnect_bot")

# (guild_id, voice_channel_id) -> UTC time when the target became alone in that channel
_alone_since: dict[tuple[int, int], datetime] = {}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _alone_threshold() -> timedelta:
    return timedelta(minutes=config.ALONE_THRESHOLD_MINUTES)


def _voice_channel_headcount(channel: discord.VoiceChannel) -> int:
    """Number of members currently in the voice channel (including the target)."""
    return len(channel.members)


def _is_target_alone_in_channel(
    channel: discord.VoiceChannel,
    target_member: discord.Member,
) -> bool:
    return target_member in channel.members and _voice_channel_headcount(channel) == 1


def _clear_guild_tracking(guild_id: int) -> None:
    for key in list(_alone_since):
        if key[0] == guild_id:
            del _alone_since[key]


def _sync_alone_timer(
    guild: discord.Guild,
    target_member: discord.Member | None,
) -> None:
    """
    Update alone timers for one guild based on where the target is now.
    Starts the timer when alone; clears it when not alone or not in voice.
    """
    if target_member is None or target_member.voice is None or target_member.voice.channel is None:
        _clear_guild_tracking(guild.id)
        return

    active_channel = target_member.voice.channel
    active_key = (guild.id, active_channel.id)

    if _is_target_alone_in_channel(active_channel, target_member):
        if active_key not in _alone_since:
            _alone_since[active_key] = _utc_now()
            log.info(
                "Target user %s is alone in #%s (%s); timer started.",
                config.TARGET_USER_ID,
                active_channel.name,
                active_channel.id,
            )
    else:
        if active_key in _alone_since:
            log.info(
                "Target user %s is no longer alone in #%s; timer reset.",
                config.TARGET_USER_ID,
                active_channel.name,
            )
        _alone_since.pop(active_key, None)

    # Target moved channels or left: drop stale entries for this guild
    for key in list(_alone_since):
        if key[0] == guild.id and key != active_key:
            del _alone_since[key]


async def _resolve_target_member(guild: discord.Guild) -> discord.Member | None:
    member = guild.get_member(config.TARGET_USER_ID)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(config.TARGET_USER_ID)
    except discord.NotFound:
        return None
    except discord.HTTPException as exc:
        log.warning("Could not fetch target member in guild %s: %s", guild.id, exc)
        return None


async def _refresh_guild_tracking(guild: discord.Guild) -> None:
    target = await _resolve_target_member(guild)
    _sync_alone_timer(guild, target)


async def _send_disconnect_notice(
    guild: discord.Guild,
    target: discord.Member,
    voice_channel: discord.VoiceChannel,
    alone_minutes: int,
) -> None:
    """Post a message to NOTIFY_CHANNEL_ID after disconnecting the target."""
    if config.NOTIFY_CHANNEL_ID <= 0:
        return

    notify_channel = guild.get_channel(config.NOTIFY_CHANNEL_ID)
    if notify_channel is None:
        try:
            notify_channel = await guild.fetch_channel(config.NOTIFY_CHANNEL_ID)
        except discord.NotFound:
            log.error(
                "Notify channel %s not found in guild %s.",
                config.NOTIFY_CHANNEL_ID,
                guild.id,
            )
            return
        except discord.HTTPException as exc:
            log.error("Could not fetch notify channel %s: %s", config.NOTIFY_CHANNEL_ID, exc)
            return

    if not isinstance(notify_channel, discord.TextChannel):
        log.error(
            "NOTIFY_CHANNEL_ID %s is not a text channel (got %s).",
            config.NOTIFY_CHANNEL_ID,
            type(notify_channel).__name__,
        )
        return

    me = guild.me
    if me is None:
        return

    perms = notify_channel.permissions_for(me)
    if not perms.send_messages:
        log.error(
            "Missing Send Messages permission in #%s (%s).",
            notify_channel.name,
            notify_channel.id,
        )
        return

    content = (
        f"{target.mention}, stop afk-ing. Go to bed. Or work. Or go queue it up."
        #f"after being alone for **{alone_minutes}** minutes."
    )
    try:
        await notify_channel.send(content)
    except discord.Forbidden:
        log.error(
            "Forbidden sending disconnect notice to #%s. Check channel overwrites and Send Messages.",
            notify_channel.name,
        )
    except discord.HTTPException as exc:
        log.error("HTTP error sending disconnect notice: %s", exc)


async def _disconnect_if_still_alone(
    guild: discord.Guild,
    channel_id: int,
    alone_since: datetime,
) -> None:
    """Disconnect the target if they have been alone long enough and still qualify."""
    elapsed = _utc_now() - alone_since
    if elapsed < _alone_threshold():
        return

    channel = guild.get_channel(channel_id)
    if not isinstance(channel, discord.VoiceChannel):
        del _alone_since[(guild.id, channel_id)]
        return

    target = await _resolve_target_member(guild)
    if target is None:
        del _alone_since[(guild.id, channel_id)]
        return

    if target.voice is None or target.voice.channel is None or target.voice.channel.id != channel_id:
        del _alone_since[(guild.id, channel_id)]
        return

    if not _is_target_alone_in_channel(channel, target):
        del _alone_since[(guild.id, channel_id)]
        log.info("Skipping disconnect: target is no longer alone in #%s.", channel.name)
        return

    # Bot needs Move Members to pull users from voice
    me = guild.me
    if me is None:
        log.error("Cannot disconnect: bot member is unknown in guild %s.", guild.id)
        return

    perms = channel.permissions_for(me)
    if not perms.move_members:
        log.error(
            "Missing Move Members permission in guild %s, channel #%s. "
            "Grant the bot Move Members (and ensure its role is above the target's).",
            guild.id,
            channel.name,
        )
        return

    alone_minutes = int(elapsed.total_seconds() // 60)
    try:
        await target.move_to(None)
        log.info(
            "Disconnected user %s from #%s after %s minutes alone.",
            config.TARGET_USER_ID,
            channel.name,
            alone_minutes,
        )
        await _send_disconnect_notice(guild, target, channel, alone_minutes)
    except discord.Forbidden:
        log.error(
            "Forbidden while moving user %s out of #%s. Check role hierarchy and Move Members.",
            config.TARGET_USER_ID,
            channel.name,
        )
    except discord.HTTPException as exc:
        log.error("HTTP error disconnecting user %s: %s", config.TARGET_USER_ID, exc)
    finally:
        del _alone_since[(guild.id, channel_id)]


def _validate_config() -> None:
    if not config.DISCORD_TOKEN:
        raise SystemExit(
            "DISCORD_TOKEN is not set. Add it to .env (see .env.example) or set the environment variable."
        )
    if config.DISCORD_TOKEN.count(".") != 2:
        raise SystemExit(
            "DISCORD_TOKEN does not look like a bot token (expected three dot-separated parts). "
            "Use Bot → Token in the Developer Portal, not the OAuth2 Client Secret."
        )
    if config.TARGET_USER_ID <= 0:
        raise SystemExit(
            "TARGET_USER_ID is not set. Set config.TARGET_USER_ID or TARGET_USER_ID env var."
        )


intents = discord.Intents.default()
intents.guilds = True
intents.voice_states = True
intents.members = True

bot = discord.Client(intents=intents)


@bot.event
async def on_ready() -> None:
    log.info("Logged in as %s (%s)", bot.user, bot.user.id if bot.user else "?")
    for guild in bot.guilds:
        await _refresh_guild_tracking(guild)
    if not check_alone_users.is_running():
        check_alone_users.start()


@bot.event
async def on_voice_state_update(
    member: discord.Member,
    before: discord.VoiceState,
    after: discord.VoiceState,
) -> None:
    """
    Recompute alone state when anyone joins, leaves, or moves voice channels.
    Joining another user resets the timer immediately via _sync_alone_timer.
    """
    if member.guild is None:
        return

    # Any voice change in the guild can affect whether the target is alone
    if member.id == config.TARGET_USER_ID or before.channel or after.channel:
        await _refresh_guild_tracking(member.guild)


@tasks.loop(seconds=config.CHECK_INTERVAL_SECONDS)
async def check_alone_users() -> None:
    """Periodic safety net: disconnect users who exceeded the alone threshold."""
    if not bot.is_ready():
        return

    due: list[tuple[discord.Guild, int, datetime]] = []
    threshold = _alone_threshold()
    now = _utc_now()

    for (guild_id, channel_id), alone_since in list(_alone_since.items()):
        if now - alone_since < threshold:
            continue
        guild = bot.get_guild(guild_id)
        if guild is None:
            del _alone_since[(guild_id, channel_id)]
            continue
        due.append((guild, channel_id, alone_since))

    for guild, channel_id, alone_since in due:
        await _disconnect_if_still_alone(guild, channel_id, alone_since)


@check_alone_users.before_loop
async def _before_check_alone_users() -> None:
    await bot.wait_until_ready()


@check_alone_users.error
async def _check_alone_users_error(exc: BaseException) -> None:
    log.exception("Background check task failed: %s", exc)


def main() -> None:
    _validate_config()
    bot.run(config.DISCORD_TOKEN)


if __name__ == "__main__":
    main()
