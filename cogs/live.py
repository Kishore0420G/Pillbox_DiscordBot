"""
cogs/live.py  ─  YouTube Live / Video / Shorts Notifier  (Carl-bot style)

Polls YouTube channels every few minutes and posts a plain-text message
with the YouTube link — Discord auto-embeds the video preview, exactly
like Carl-bot does.

Requirements:
    pip install aiohttp

Setup in config.py:
    YOUTUBE_API_KEY = "YOUR_YOUTUBE_DATA_API_V3_KEY"
"""

import asyncio
import discord
import json
import pathlib
import xml.etree.ElementTree as ET
import aiohttp
from datetime import timezone, timedelta
from discord.ext import commands, tasks
from discord import app_commands

try:
    from config import YOUTUBE_API_KEY
except (ImportError, AttributeError):
    YOUTUBE_API_KEY = None
    print("[live.py] WARNING: YOUTUBE_API_KEY not found in config.py")

# ── Indian Standard Time (UTC +5:30) ─────────────────────────────────────────
IST = timezone(timedelta(hours=5, minutes=30))

DATA_FILE = pathlib.Path(__file__).parent / "live_data.json"

POLL_MINUTES = 5  # How often to poll YouTube (in minutes)

# ── Notification message templates (Carl-bot style) ───────────────────────────
MESSAGES = {
    "live":     "{role}{name} is **LIVE** !!! , {url}",
    "upcoming": "{role}{name} scheduled a **stream** ! , {url}",
    "video":    "{role}{name} posted a new **video** ! , {url}",
    "short":    "{role}{name} posted a new **Short** ! , {url}",
}

# ── In-memory config ──────────────────────────────────────────────────────────
live_config = {
    "subscriptions": [],
    "notified_ids": []
}

_live_lock = asyncio.Lock()


def _write_live_sync(data: dict):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)


async def save_data():
    async with _live_lock:
        try:
            await asyncio.to_thread(_write_live_sync, live_config)
        except Exception as e:
            print(f"[live.py] Error saving data: {e}")


def load_data():
    if not DATA_FILE.exists():
        return
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        live_config["subscriptions"] = data.get("subscriptions", [])
        live_config["notified_ids"]  = data.get("notified_ids", [])
    except Exception as e:
        print(f"[live.py] Error loading data: {e}")


load_data()


# ── Helpers ───────────────────────────────────────────────────────────────────

def short_url(video_id: str) -> str:
    return f"https://youtu.be/{video_id}"


def classify_video(detail: dict) -> str:
    """Classify a video detail item as live / upcoming / short / video."""
    snippet     = detail.get("snippet", {})
    live_status = snippet.get("liveBroadcastContent", "none")

    if live_status == "live":
        return "live"
    if live_status == "upcoming":
        return "upcoming"

    # Shorts: duration <= PT60S with no hours/minutes component
    duration = detail.get("contentDetails", {}).get("duration", "")
    if duration.startswith("PT") and "H" not in duration and "M" not in duration:
        sec_str = duration[2:].replace("S", "")
        try:
            if int(sec_str) <= 60:
                return "short"
        except ValueError:
            pass

    return "video"


# ══════════════════════════════════════════════════════════════════════════════
#  COG
# ══════════════════════════════════════════════════════════════════════════════

class Live(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.session: aiohttp.ClientSession | None = None
        self.poll_task.start()

    async def cog_load(self):
        self.session = aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"})

    async def cog_unload(self):
        self.poll_task.cancel()
        if self.session and not self.session.closed:
            await self.session.close()

    # ── Background poll ────────────────────────────────────────────────────────
    @tasks.loop(minutes=POLL_MINUTES)
    async def poll_task(self):
        await self.poll_all_channels()

    @poll_task.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

    async def poll_all_channels(self):
        if not live_config["subscriptions"]:
            return
        if not YOUTUBE_API_KEY:
            return

        for sub in live_config["subscriptions"]:
            try:
                await self._poll_one(sub)
            except Exception as e:
                print(f"[live.py] Error polling {sub.get('name', '?')}: {e}")

    async def _poll_one(self, sub: dict):
        if not self.session or self.session.closed:
            return

        yt_channel_id  = sub["channel_id"]
        discord_ch_id  = sub["notify_channel_id"]
        channel_name   = sub.get("name", "YouTube Channel")
        allowed_types  = sub.get("types", ["live", "upcoming", "video", "short"])
        ping_role_id   = sub.get("ping_role_id")
        custom_msg     = sub.get("custom_messages", {})

        discord_channel = self.bot.get_channel(discord_ch_id)
        if discord_channel is None:
            return

        # ── 1. Fetch recent videos from free RSS Feed (0 Quota) ───────────────
        collected_ids: list[str] = []
        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={yt_channel_id}"
        
        try:
            async with self.session.get(rss_url, timeout=15) as resp:
                if resp.status != 200:
                    print(f"[live.py] RSS error for {channel_name}: HTTP {resp.status}")
                    return
                rss_xml = await resp.text()

            root = ET.fromstring(rss_xml)
            ns = {'yt': 'http://www.youtube.com/xml/schemas/2015'}
            for entry in root.findall('{http://www.w3.org/2005/Atom}entry'):
                vid_id = entry.find('yt:videoId', ns)
                if vid_id is not None and vid_id.text:
                    if vid_id.text not in collected_ids:
                        collected_ids.append(vid_id.text)
        except Exception as e:
            print(f"[live.py] RSS error for {channel_name}: {e}")
            return

        if not collected_ids:
            return

        # ── 2. Fetch full details for all collected IDs ──────────────────────────
        try:
            params = {
                "part": "snippet,contentDetails,liveStreamingDetails",
                "id": ",".join(collected_ids),
                "key": YOUTUBE_API_KEY
            }
            url = "https://www.googleapis.com/youtube/v3/videos"
            async with self.session.get(url, params=params, timeout=15) as resp:
                if resp.status != 200:
                    err_text = await resp.text()
                    print(f"[live.py] Details API error for {channel_name}: HTTP {resp.status} - {err_text}")
                    return
                details_data = await resp.json()
        except Exception as e:
            print(f"[live.py] Network error during details fetch for {channel_name}: {e}")
            return

        # Detect if this is the first poll ever (meaning we shouldn't spam old videos)
        is_first_poll = sub.get("first_poll_done") is not True

        for detail in details_data.get("items", []):
            vid_id = detail.get("id")
            if not vid_id:
                continue

            # Skip already notified
            if vid_id in live_config["notified_ids"]:
                continue

            kind = classify_video(detail)
            if kind not in allowed_types:
                continue

            # If it's our very first poll for this channel, just cache the ID and don't announce it.
            if is_first_poll:
                live_config["notified_ids"].append(vid_id)
                continue

            # ── Build Carl-bot-style plain-text message ────────────────────────
            role_ping = f"<@&{ping_role_id}> " if ping_role_id else ""
            vid_url   = short_url(vid_id)
            template  = custom_msg.get(kind) or MESSAGES[kind]
            content   = template.format(name=channel_name, url=vid_url, role=role_ping)

            try:
                await discord_channel.send(content, suppress_embeds=False)

                # Mark as notified; cap at 500 entries
                live_config["notified_ids"].append(vid_id)
                if len(live_config["notified_ids"]) > 500:
                    live_config["notified_ids"] = live_config["notified_ids"][-500:]

            except discord.Forbidden:
                print(f"[live.py] Missing permission to send in channel {discord_ch_id}")
            except Exception as e:
                print(f"[live.py] Failed to send notification: {e}")

        # After processing, mark first poll as done and save
        if is_first_poll:
            sub["first_poll_done"] = True
            print(f"[live.py] Finished first poll cache for {channel_name} (silenced notifications).")
        await save_data()

    # ═══════════════════════════════════════════════════════════════════════════
    #  SLASH / HYBRID ADMIN COMMANDS
    # ═══════════════════════════════════════════════════════════════════════════
    
    @commands.hybrid_command(name="addchannel", description="Subscribe to a YouTube channel for notifications")
    @app_commands.describe(
        yt_channel_id="The YouTube Channel ID (starts with UC)",
        notify_channel="The Discord channel to post notifications in",
        name="A display name for this channel"
    )
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def add_channel(self, ctx: commands.Context, yt_channel_id: str, notify_channel: discord.TextChannel, *, name: str = "YouTube Channel"):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass

        for sub in live_config["subscriptions"]:
            if sub["channel_id"] == yt_channel_id and sub["notify_channel_id"] == notify_channel.id:
                await ctx.send(f"⚠️ **{name}** is already tracked in {notify_channel.mention}.", ephemeral=True)
                return

        live_config["subscriptions"].append({
            "channel_id":       yt_channel_id,
            "notify_channel_id": notify_channel.id,
            "name":             name,
            "types":            ["live", "upcoming", "video", "short"],
            "ping_role_id":     None,
            "custom_messages":  {},
            "first_poll_done":  False
        })
        await save_data()
        await ctx.send(
            f"✅ Now tracking **{name}** → {notify_channel.mention}\n"
            f"Notifications for: 🔴 Live • 📅 Upcoming • 🎬 Video • ⚡ Shorts\n"
            f"Polling every **{POLL_MINUTES} minutes**.",
            ephemeral=True
        )

    @commands.hybrid_command(name="removechannel", description="Remove a YouTube channel subscription")
    @app_commands.describe(yt_channel_id="The YouTube Channel ID to remove")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def remove_channel(self, ctx: commands.Context, yt_channel_id: str):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass

        before = len(live_config["subscriptions"])
        live_config["subscriptions"] = [
            s for s in live_config["subscriptions"]
            if s["channel_id"] != yt_channel_id
        ]
        if len(live_config["subscriptions"]) == before:
            await ctx.send(f"❌ No subscription found for `{yt_channel_id}`.", ephemeral=True)
            return
        await save_data()
        await ctx.send(f"✅ Removed subscription for `{yt_channel_id}`.", ephemeral=True)

    @commands.hybrid_command(name="setpingrole", description="Set a role to ping when new content is posted")
    @app_commands.describe(yt_channel_id="The YouTube Channel ID", role="The Discord Role to ping")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def set_ping_role(self, ctx: commands.Context, yt_channel_id: str, role: discord.Role):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass

        for sub in live_config["subscriptions"]:
            if sub["channel_id"] == yt_channel_id:
                sub["ping_role_id"] = role.id
                await save_data()
                await ctx.send(f"✅ **{sub['name']}** will now ping {role.mention} on new content.", ephemeral=True)
                return
        await ctx.send(f"❌ No subscription found for `{yt_channel_id}`.", ephemeral=True)

    @commands.hybrid_command(name="removepingrole", description="Remove the ping role for a tracked channel")
    @app_commands.describe(yt_channel_id="The YouTube Channel ID")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def remove_ping_role(self, ctx: commands.Context, yt_channel_id: str):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass

        for sub in live_config["subscriptions"]:
            if sub["channel_id"] == yt_channel_id:
                sub["ping_role_id"] = None
                await save_data()
                await ctx.send(f"✅ Removed ping role for **{sub['name']}**.", ephemeral=True)
                return
        await ctx.send(f"❌ No subscription found for `{yt_channel_id}`.", ephemeral=True)

    @commands.hybrid_command(name="settypes", description="Set which content types to notify about (e.g. live video)")
    @app_commands.describe(yt_channel_id="The YouTube Channel ID", types="Space separated list: live upcoming video short")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def set_types(self, ctx: commands.Context, yt_channel_id: str, *, types: str):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass

        valid     = {"live", "upcoming", "video", "short"}
        requested = {t.strip().lower() for t in types.split()}
        invalid   = requested - valid
        if invalid:
            await ctx.send(f"❌ Invalid types: `{', '.join(invalid)}`\nValid: `live` `upcoming` `video` `short`", ephemeral=True)
            return

        for sub in live_config["subscriptions"]:
            if sub["channel_id"] == yt_channel_id:
                sub["types"] = list(requested)
                await save_data()
                icons = {"live": "🔴", "upcoming": "📅", "video": "🎬", "short": "⚡"}
                type_str = " • ".join(f"{icons[t]} {t.capitalize()}" for t in requested)
                await ctx.send(f"✅ **{sub['name']}** now notifies for: {type_str}", ephemeral=True)
                return
        await ctx.send(f"❌ No subscription found for `{yt_channel_id}`.", ephemeral=True)

    @commands.hybrid_command(name="setlivemsg", description="Customise the notification message for a content type")
    @app_commands.describe(yt_channel_id="The YouTube Channel ID", kind="live, upcoming, video, or short", message="The custom message text")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def set_live_msg(self, ctx: commands.Context, yt_channel_id: str, kind: str, *, message: str):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass

        valid = {"live", "upcoming", "video", "short"}
        if kind not in valid:
            await ctx.send(f"❌ Invalid type: `{kind}`. Valid: `live` `upcoming` `video` `short`", ephemeral=True)
            return

        for sub in live_config["subscriptions"]:
            if sub["channel_id"] == yt_channel_id:
                sub.setdefault("custom_messages", {})[kind] = message
                await save_data()
                await ctx.send(f"✅ Custom `{kind}` message set for **{sub['name']}**:\n> {message}", ephemeral=True)
                return
        await ctx.send(f"❌ No subscription found for `{yt_channel_id}`.", ephemeral=True)

    @commands.hybrid_command(name="listchannels", description="List all subscribed YouTube channels")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def list_channels(self, ctx: commands.Context):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass

        if not live_config["subscriptions"]:
            await ctx.send("📭 No YouTube channels subscribed. Use `/addchannel` to add one.", ephemeral=True)
            return

        embed = discord.Embed(title="📺  YouTube Subscriptions", color=0xFF0000)
        embed.set_footer(text=f"Polling every {POLL_MINUTES} minutes")

        icons = {"live": "🔴", "upcoming": "📅", "video": "🎬", "short": "⚡"}
        for sub in live_config["subscriptions"]:
            notify_ch = f"<#{sub['notify_channel_id']}>"
            ping_role = f"<@&{sub['ping_role_id']}>" if sub.get("ping_role_id") else "None"
            type_str  = " ".join(icons.get(t, t) for t in sub.get("types", []))
            embed.add_field(
                name=f"📺  {sub['name']}",
                value=(
                    f"🆔 `{sub['channel_id']}`\n"
                    f"📣 {notify_ch}\n"
                    f"🔔 {ping_role}\n"
                    f"📦 {type_str}"
                ),
                inline=False
            )
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="pollnow", description="Manually trigger a YouTube poll right now")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def poll_now(self, ctx: commands.Context):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass
        msg = await ctx.send("🔍 Polling YouTube channels now...", ephemeral=True)
        await self.poll_all_channels()
        try:
            await msg.edit(content="✅ Poll complete!")
        except Exception:
            await ctx.send("✅ Poll complete!", ephemeral=True)

    @commands.hybrid_command(name="clearliveids", description="Clear notified IDs cache (next poll re-caches silently)")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def clear_live_ids(self, ctx: commands.Context):
        if ctx.message:
            try: await ctx.message.delete()
            except: pass
        live_config["notified_ids"].clear()
        
        # Reset the "first poll done" flag so it rebuilds the cache silently
        for sub in live_config["subscriptions"]:
            sub["first_poll_done"] = False
            
        await save_data()
        await ctx.send("✅ Cleared all notified video IDs. Next poll will quietly rebuild the cache.", ephemeral=True)

    # ── Error handlers ─────────────────────────────────────────────────────────
    @add_channel.error
    @remove_channel.error
    @set_ping_role.error
    @remove_ping_role.error
    @set_types.error
    @set_live_msg.error
    @list_channels.error
    @poll_now.error
    @clear_live_ids.error
    async def admin_cmd_error(self, ctx, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.", ephemeral=True)
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(f"⚠️ Missing arguments. Please check `/help {ctx.command.name}`.", ephemeral=True)
        else:
            await ctx.send(f"⚠️ Error: {error}", ephemeral=True)

# ══════════════════════════════════════════════════════════════════════════════
#  SETUP
# ══════════════════════════════════════════════════════════════════════════════

async def setup(bot: commands.Bot):
    if not YOUTUBE_API_KEY:
        print("[live.py] Skipping — YOUTUBE_API_KEY not set in config.py.")
        return
    await bot.add_cog(Live(bot))
