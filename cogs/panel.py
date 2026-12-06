"""
cogs/panel.py  ─  Clock-in / Clock-out Attendance Panel

Config expected in config.py  (use whatever name matches yours):
    CITIES = ["Dubai", "Abu Dhabi", "Sharjah"]
"""

import asyncio
import discord
import json
import pathlib
from discord.ext import commands
from discord import app_commands
from datetime import datetime, timezone, timedelta

# ── Indian Standard Time (UTC +5:30) ─────────────────────────────────────────
IST = timezone(timedelta(hours=5, minutes=30))

DATA_FILE = pathlib.Path(__file__).parent / "attendance_data.json"

# ── Import your cities from config.py ────────────────────────────────────────
# Tries common variable names. Edit the import to match yours exactly.
try:
    from config import CITIES                         # e.g. CITIES = ["Dubai", ...]
except (ImportError, AttributeError):
    try:
        from config import cities as CITIES           # lowercase fallback
    except (ImportError, AttributeError):
        try:
            from config import CITY_LIST as CITIES   # another common name
        except (ImportError, AttributeError):
            CITIES = ["City A", "City B", "City C"]  # ← hardcode here if above fails

AUTO_END_MINUTES = 60   # clock-in auto-ends after this many minutes

# ── In-memory stores (data resets on bot restart — use a DB for persistence) ─
# active:  { user_id: { city, start, guild_name, task } }
# history: { user_id: [ { city, start, end, minutes, guild_name, reason } ] }
active_sessions:  dict[int, dict] = {}
duty_history:     dict[int, list] = {}
registered_panels: list[dict] = []
registered_active_only: list[dict] = []


_save_lock = asyncio.Lock()


def _write_file_sync(data: dict):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)


async def save_data():
    async with _save_lock:
        active_json = {}
        for uid, sess in active_sessions.items():
            active_json[str(uid)] = {
                "city": sess["city"],
                "start": sess["start"].isoformat(),
                "guild_name": sess["guild_name"]
            }

        history_json = {}
        for uid, records in duty_history.items():
            history_json[str(uid)] = [
                {
                    "city": r["city"],
                    "start": r["start"].isoformat(),
                    "end": r["end"].isoformat(),
                    "minutes": r["minutes"],
                    "guild_name": r["guild_name"],
                    "reason": r["reason"]
                }
                for r in records
            ]

        data = {
            "active_sessions": active_json,
            "duty_history": history_json,
            "registered_panels": registered_panels,
            "registered_active_only": registered_active_only
        }
        try:
            await asyncio.to_thread(_write_file_sync, data)
        except Exception as e:
            print(f"[panel.py] Error saving attendance data: {e}")


async def send_auto_end_dm(bot: commands.Bot, user_id: int, record: dict):
    user = bot.get_user(user_id)
    if user is None:
        try:
            user = await bot.fetch_user(user_id)
        except Exception:
            return

    embed = discord.Embed(
        title="⏰  Clock-in Auto Ended",
        description=(
            f"Your clock-in in **{record['guild_name']}** was automatically "
            f"ended after **{AUTO_END_MINUTES} minutes**."
        ),
        color=discord.Color.orange(),
    )
    embed.add_field(name="🌆 City",      value=record["city"],          inline=True)
    embed.add_field(name="🏢 Server",    value=record["guild_name"],    inline=True)
    embed.add_field(name="🟢 Clock-in",  value=fmt_dt(record["start"]), inline=False)
    embed.add_field(name="🔴 Clock-out", value=fmt_dt(record["end"]),   inline=False)
    embed.add_field(name="⏱️ Duration",  value=f"**{record['minutes']} minutes**", inline=False)
    embed.set_footer(text="Use the panel to clock in again.")

    try:
        await user.send(embed=embed)
    except discord.Forbidden:
        print(f"[panel.py] User {user_id} has DMs disabled. Could not send auto-end summary.")



async def load_data(bot: commands.Bot):
    # Wait until bot is logged in and ready before restoring sessions/DMs
    await bot.wait_until_ready()

    if not DATA_FILE.exists():
        return
    
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"Error loading attendance data: {e}")
        return

    # Clear current stores
    active_sessions.clear()
    duty_history.clear()
    registered_panels.clear()
    registered_active_only.clear()

    # Load registered panels
    registered_panels.extend(data.get("registered_panels", []))
    registered_active_only.extend(data.get("registered_active_only", []))

    # Load history
    history_raw = data.get("duty_history", {})
    for uid_str, records in history_raw.items():
        uid = int(uid_str)
        parsed_records = []
        for r in records:
            parsed_records.append({
                "city": r["city"],
                "start": datetime.fromisoformat(r["start"]),
                "end": datetime.fromisoformat(r["end"]),
                "minutes": r["minutes"],
                "guild_name": r["guild_name"],
                "reason": r["reason"]
            })
        duty_history[uid] = parsed_records

    # Load active sessions
    active_raw = data.get("active_sessions", {})
    now = datetime.now(IST)
    for uid_str, sess in active_raw.items():
        uid = int(uid_str)
        start_time = datetime.fromisoformat(sess["start"])
        
        # Check if it should have auto-ended
        elapsed_seconds = (now - start_time).total_seconds()
        remaining_seconds = (AUTO_END_MINUTES * 60) - elapsed_seconds
        
        if remaining_seconds <= 0:
            # Auto-end immediately
            end_time = start_time + timedelta(minutes=AUTO_END_MINUTES)
            minutes = float(AUTO_END_MINUTES)
            
            record = {
                "city": sess["city"],
                "start": start_time,
                "end": end_time,
                "minutes": minutes,
                "guild_name": sess["guild_name"],
                "reason": "auto",
            }
            duty_history.setdefault(uid, []).append(record)
            
            # Send DM notification about the auto-clockout that happened while offline
            asyncio.create_task(send_auto_end_dm(bot, uid, record))
        else:
            # Re-create active session and schedule task
            task = asyncio.create_task(auto_end_task(bot, uid, remaining_seconds))
            active_sessions[uid] = {
                "city": sess["city"],
                "start": start_time,
                "guild_name": sess["guild_name"],
                "task": task
            }
            
    # Save back clean state
    await save_data()
    # Update active doctors list on all panel messages
    await update_all_panels(bot)


# ══════════════════════════════════════════════════════════════════════════════
#  HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def fmt_dt(dt: datetime) -> str:
    return dt.astimezone(IST).strftime("%d %b %Y  %H:%M IST")


def _active_doctors_embed() -> discord.Embed:
    embed = discord.Embed(
        title="🟢 ACTIVE DOCTORS",
        color=discord.Color.green()
    )
    
    if not active_sessions:
        embed.description = "*No doctors currently on duty.*"
        return embed
        
    lines = []
    for uid, sess in active_sessions.items():
        start_str = fmt_dt(sess["start"])
        lines.append(f"• <@{uid}> - **{sess['city']}** (Since: {start_str})")
        
    embed.description = "\n".join(lines)
    return embed


async def update_all_panels(bot: commands.Bot):
    active_docs_embed = _active_doctors_embed()
    panel_embed = Panel._panel_embed()
    
    # 1. Update registered control panels (only has the static panel embed)
    panels_to_remove = []
    for panel in registered_panels:
        channel_id = panel["channel_id"]
        message_id = panel["message_id"]
        
        channel = bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await bot.fetch_channel(channel_id)
            except Exception:
                panels_to_remove.append(panel)
                continue
                
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(embed=panel_embed)
        except discord.NotFound:
            panels_to_remove.append(panel)
        except Exception as e:
            print(f"Error updating panel message {message_id}: {e}")
            
    if panels_to_remove:
        for p in panels_to_remove:
            if p in registered_panels:
                registered_panels.remove(p)
                
    # 2. Update registered active-only panels
    active_only_to_remove = []
    for active_panel in registered_active_only:
        channel_id = active_panel["channel_id"]
        message_id = active_panel["message_id"]
        
        channel = bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await bot.fetch_channel(channel_id)
            except Exception:
                active_only_to_remove.append(active_panel)
                continue
                
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(embed=active_docs_embed)
        except discord.NotFound:
            active_only_to_remove.append(active_panel)
        except Exception as e:
            print(f"Error updating active message {message_id}: {e}")
            
    if active_only_to_remove:
        for p in active_only_to_remove:
            if p in registered_active_only:
                registered_active_only.remove(p)
                
    await save_data()


async def close_session(bot: commands.Bot, user_id: int, reason: str = "manual") -> dict | None:
    """
    Ends an active session, saves to history, cancels auto-end task.
    Returns the completed record or None if no session existed.
    """
    session = active_sessions.pop(user_id, None)
    if session is None:
        return None

    # Cancel the auto-end background task
    task: asyncio.Task = session.get("task")
    if task and not task.done():
        try:
            if task != asyncio.current_task():
                task.cancel()
        except Exception:
            pass

    end_time   = datetime.now(IST)
    start_time = session["start"]
    minutes    = round((end_time - start_time).total_seconds() / 60, 1)

    record = {
        "city":       session["city"],
        "start":      start_time,
        "end":        end_time,
        "minutes":    minutes,
        "guild_name": session["guild_name"],
        "reason":     reason,
    }
    duty_history.setdefault(user_id, []).append(record)
    await save_data()
    await update_all_panels(bot)
    return record


async def auto_end_task(bot: commands.Bot, user_id: int, delay_seconds: float = None):
    """Background task: auto-end session after delay_seconds (or AUTO_END_MINUTES) and DM user."""
    if delay_seconds is None:
        delay_seconds = AUTO_END_MINUTES * 60
    await asyncio.sleep(delay_seconds)

    if user_id not in active_sessions:
        return                          # already manually clocked out

    record = await close_session(bot, user_id, reason="auto")
    if not record:
        return

    await send_auto_end_dm(bot, user_id, record)


# ══════════════════════════════════════════════════════════════════════════════
#  CITY SELECT  (shown after pressing Clock In — ephemeral, 60 s timeout)
# ══════════════════════════════════════════════════════════════════════════════

class CitySelect(discord.ui.Select):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        options = [
            discord.SelectOption(label=city, value=city, emoji="🌆")
            for city in CITIES[:25]   # Discord max: 25 options
        ]
        super().__init__(
            placeholder="🌆  Select your city…",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        user_id = interaction.user.id

        if user_id in active_sessions:
            await interaction.response.edit_message(
                content="⚠️ You are already clocked in! Clock out first.",
                view=None,
            )
            return

        city       = self.values[0]
        start_time = datetime.now(IST)
        guild_name = interaction.guild.name if interaction.guild else "Direct Message"

        # Start the auto-end background task
        task = asyncio.create_task(auto_end_task(self.bot, user_id))

        active_sessions[user_id] = {
            "city":       city,
            "start":      start_time,
            "guild_name": guild_name,
            "task":       task,
        }
        await save_data()
        await update_all_panels(self.bot)

        # ── DM the user ───────────────────────────────────────────────────────
        dm_embed = discord.Embed(
            title="🟢  Clock-in Started",
            color=discord.Color.green(),
        )
        dm_embed.add_field(name="🌆 City",    value=city,             inline=True)
        dm_embed.add_field(name="🏢 Server",  value=guild_name,       inline=True)
        dm_embed.add_field(name="🕐 Started", value=fmt_dt(start_time), inline=False)
        dm_embed.set_footer(text=f"Auto clock-out in {AUTO_END_MINUTES} minutes.")

        try:
            await interaction.user.send(embed=dm_embed)
        except discord.Forbidden:
            pass

        # ── Confirm in channel (ephemeral) ────────────────────────────────────
        await interaction.response.edit_message(
            content=(
                f"✅  Clocked in at **{city}**\n"
                f"🕐  **{fmt_dt(start_time)}**\n"
                f"📬  Check your DMs!"
            ),
            view=None,
        )


class CitySelectView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=60)
        self.add_item(CitySelect(bot))


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN PANEL VIEW  (persistent — survives bot restarts)
# ══════════════════════════════════════════════════════════════════════════════

class PanelView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)   # never expires
        self.bot = bot

    # ── 🟢 CLOCK IN ───────────────────────────────────────────────────────────
    @discord.ui.button(
        label="🟢  Clock In",
        style=discord.ButtonStyle.success,
        custom_id="panel:clockin",
    )
    async def clockin_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        if interaction.user.id in active_sessions:
            await interaction.response.send_message(
                "⚠️ You are already clocked in!\nPress **🔴 Clock Out** to end your current shift.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            "🌆  **Select your city to begin your shift:**",
            view=CitySelectView(self.bot),
            ephemeral=True,
        )

    # ── 🔴 CLOCK OUT ──────────────────────────────────────────────────────────
    @discord.ui.button(
        label="🔴  Clock Out",
        style=discord.ButtonStyle.danger,
        custom_id="panel:clockout",
    )
    async def clockout_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        user_id = interaction.user.id

        if user_id not in active_sessions:
            await interaction.response.send_message(
                "❌ You are not clocked in.", ephemeral=True
            )
            return

        record = await close_session(self.bot, user_id, reason="manual")
        guild_name = interaction.guild.name if interaction.guild else "Direct Message"

        # ── DM summary ────────────────────────────────────────────────────────
        dm_embed = discord.Embed(
            title="🔴  Clocked Out",
            color=discord.Color.red(),
        )
        dm_embed.add_field(name="🌆 City",       value=record["city"],          inline=True)
        dm_embed.add_field(name="🏢 Server",     value=guild_name,              inline=True)
        dm_embed.add_field(name="🟢 Clock-in",   value=fmt_dt(record["start"]), inline=False)
        dm_embed.add_field(name="🔴 Clock-out",  value=fmt_dt(record["end"]),   inline=False)
        dm_embed.add_field(
            name="⏱️ Duration",
            value=f"**{record['minutes']} min  ({round(record['minutes']/60, 2)} hrs)**",
            inline=False,
        )
        dm_embed.set_footer(text="Thanks for your duty!")

        try:
            await interaction.user.send(embed=dm_embed)
        except discord.Forbidden:
            pass

        # ── Ephemeral confirmation ─────────────────────────────────────────────
        await interaction.response.send_message(
            f"✅  Clocked out from **{record['city']}**\n"
            f"⏱️  Duration: **{record['minutes']} min**\n"
            f"📬  Full summary sent to your DMs.",
            ephemeral=True,
        )

    # ── 📊 TOTAL ───────────────────────────────────────────────────────────────
    @discord.ui.button(
        label="📊  Total",
        style=discord.ButtonStyle.primary,
        custom_id="panel:total",
    )
    async def total_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        user_id = interaction.user.id
        records = duty_history.get(user_id, [])

        if not records:
            await interaction.response.send_message(
                "📭 You have no completed clock-in records yet.\n"
                "Complete a shift first, then check Total.",
                ephemeral=True,
            )
            return

        total_min  = sum(r["minutes"] for r in records)
        total_hrs  = round(total_min / 60, 2)
        sessions_n = len(records)

        embed = discord.Embed(
            title="📊  Your Duty Summary",
            description=(
                f"**{sessions_n} session(s)**\n"
                f"🕐  Total: **{total_hrs} hrs  ({round(total_min)} min)**"
            ),
            color=0x5865F2,
        )

        # Show last 10 sessions
        for i, r in enumerate(records[-10:], 1):
            embed.add_field(
                name=f"#{i}  🌆 {r['city']}",
                value=(
                    f"📅 In:    {fmt_dt(r['start'])}\n"
                    f"📅 Out:  {fmt_dt(r['end'])}\n"
                    f"🏢 {r['guild_name']}  •  ⏱️ {r['minutes']} min"
                ),
                inline=False,
            )

        embed.set_footer(text="Showing last 10 sessions • Times in IST")

        try:
            await interaction.user.send(embed=embed)
            await interaction.response.send_message(
                "📬 Your total duty hours have been sent to your DMs!", ephemeral=True
            )
        except discord.Forbidden:
            # DMs closed — show inline as fallback
            await interaction.response.send_message(embed=embed, ephemeral=True)


# ══════════════════════════════════════════════════════════════════════════════
#  COG
# ══════════════════════════════════════════════════════════════════════════════

class Panel(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # Re-register the persistent view every time the cog loads
        bot.add_view(PanelView(bot))

    async def cog_load(self):
        asyncio.create_task(load_data(self.bot))

    # ── /panel  (slash — admin only) ──────────────────────────────────────────
    @app_commands.command(name="panel", description="Send the Clock-in / Clock-out attendance panel")
    @app_commands.checks.has_permissions(administrator=True)
    async def panel_slash(self, interaction: discord.Interaction):
        embed = self._panel_embed()
        await interaction.response.send_message(embed=embed, view=PanelView(self.bot))
        
        # Get sent message and register it
        message = await interaction.original_response()
        registered_panels.append({
            "channel_id": message.channel.id,
            "message_id": message.id
        })
        await save_data()

    # ── /active  (slash — admin only) ─────────────────────────────────────────
    @app_commands.command(name="active", description="Send the live-updating Active Doctors embed")
    @app_commands.checks.has_permissions(administrator=True)
    async def active_slash(self, interaction: discord.Interaction):
        active_docs = _active_doctors_embed()
        await interaction.response.send_message(embed=active_docs)
        
        # Get sent message and register it
        message = await interaction.original_response()
        registered_active_only.append({
            "channel_id": message.channel.id,
            "message_id": message.id
        })
        await save_data()

    # ── !panel  (prefix — admin only) ─────────────────────────────────────────
    @commands.command(name="panel")
    @commands.has_permissions(administrator=True)
    async def panel_prefix(self, ctx: commands.Context):
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass
        embed = self._panel_embed()
        
        message = await ctx.send(embed=embed, view=PanelView(self.bot))
        registered_panels.append({
            "channel_id": message.channel.id,
            "message_id": message.id
        })
        await save_data()

    # ── !active  (prefix — admin only) ────────────────────────────────────────
    @commands.command(name="active")
    @commands.has_permissions(administrator=True)
    async def active_prefix(self, ctx: commands.Context):
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass
        active_docs = _active_doctors_embed()
        
        message = await ctx.send(embed=active_docs)
        registered_active_only.append({
            "channel_id": message.channel.id,
            "message_id": message.id
        })
        await save_data()

    # ── !totalclockin  (prefix — admin only) ──────────────────────────────────
    @commands.command(name="totalclockin")
    @commands.has_permissions(administrator=True)
    async def total_clockin(self, ctx: commands.Context):
        """Show every user's full duty list, one embed per user."""
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

        if not duty_history:
            await ctx.send("📭 No clock-in records found yet.")
            return

        await ctx.send(
            f"📋 **Duty Report**  —  **{len(duty_history)}** user(s) found."
        )

        for user_id, records in duty_history.items():
            # Resolve username
            try:
                user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
                user_tag = str(user)
            except (discord.NotFound, discord.HTTPException):
                user_tag = f"Unknown User ({user_id})"

            total_min = sum(r["minutes"] for r in records)
            total_hrs = round(total_min / 60, 2)

            embed = discord.Embed(
                title=f"👤  {user_tag}",
                description=(
                    f"**{len(records)} session(s)**\n"
                    f"🕐  Total: **{total_hrs} hrs  ({round(total_min)} min)**"
                ),
                color=discord.Color.blurple(),
            )
            embed.set_footer(text=f"User ID: {user_id} • Times in IST")

            for i, r in enumerate(records, 1):
                embed.add_field(
                    name=f"#{i}  🌆 {r['city']}",
                    value=(
                        f"📅 In:    {fmt_dt(r['start'])}\n"
                        f"📅 Out:  {fmt_dt(r['end'])}\n"
                        f"🏢 {r['guild_name']}  •  ⏱️ {r['minutes']} min  "
                        f"{'🔁 auto-end' if r['reason'] == 'auto' else ''}"
                    ),
                    inline=False,
                )

                # Discord embed field limit: 25 — send intermediate embed if needed
                if i % 20 == 0 and i != len(records):
                    await ctx.send(embed=embed)
                    embed = discord.Embed(
                        title=f"👤  {user_tag}  (continued)",
                        color=discord.Color.blurple(),
                    )

            await ctx.send(embed=embed)

    # ── !check @user  (prefix — admin only) ───────────────────────────────────
    @commands.command(name="check")
    @commands.has_permissions(administrator=True)
    async def check_user(self, ctx: commands.Context, user: discord.User):
        """Check a specific user's active session and duty history."""
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

        user_id = user.id
        session = active_sessions.get(user_id)
        records = duty_history.get(user_id, [])

        if not session and not records:
            await ctx.send(f"📭 No active session or duty history found for **{user.name}**.")
            return

        embed = discord.Embed(
            title=f"👤 Duty Report: {user.name}",
            color=discord.Color.blue()
        )
        embed.set_footer(text=f"User ID: {user_id} • Times in IST")

        if session:
            now = datetime.now(IST)
            elapsed_min = round((now - session["start"]).total_seconds() / 60, 1)
            embed.add_field(
                name="🟢 Active Session",
                value=(
                    f"🌆 City: **{session['city']}**\n"
                    f"🏢 Server: **{session['guild_name']}**\n"
                    f"🕐 Started: {fmt_dt(session['start'])}\n"
                    f"⏱️ Elapsed: **{elapsed_min} min**"
                ),
                inline=False
            )
        else:
            embed.add_field(
                name="🟢 Active Session",
                value="🔴 Not clocked in.",
                inline=False
            )

        if records:
            total_min = sum(r["minutes"] for r in records)
            total_hrs = round(total_min / 60, 2)
            embed.add_field(
                name="📊 History Summary",
                value=f"**{len(records)} session(s)**\nTotal: **{total_hrs} hrs  ({round(total_min)} min)**",
                inline=False
            )

            # Show last 10 sessions
            for i, r in enumerate(records[-10:], 1):
                embed.add_field(
                    name=f"#{i}  🌆 {r['city']}",
                    value=(
                        f"📅 In:    {fmt_dt(r['start'])}\n"
                        f"📅 Out:  {fmt_dt(r['end'])}\n"
                        f"🏢 {r['guild_name']}  •  ⏱️ {r['minutes']} min  "
                        f"{'🔁 auto-end' if r['reason'] == 'auto' else ''}"
                    ),
                    inline=False
                )
        else:
            embed.add_field(
                name="📊 History Summary",
                value="📭 No completed sessions.",
                inline=False
            )

        await ctx.send(embed=embed)

    # ── !clear @user  (prefix — admin only) ───────────────────────────────────
    @commands.command(name="clear")
    @commands.has_permissions(administrator=True)
    async def clear_user(self, ctx: commands.Context, user: discord.User):
        """Reset a specific user's active session and duty history."""
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

        user_id = user.id
        
        # Pop active session if exists
        session = active_sessions.pop(user_id, None)
        if session:
            task: asyncio.Task = session.get("task")
            if task and not task.done():
                task.cancel()
        
        # Pop history if exists
        history = duty_history.pop(user_id, None)
        
        if not session and not history:
            await ctx.send(f"❌ No records or active sessions found for **{user.name}**.")
            return
            
        await save_data()
        await ctx.send(f"✅ Reset all attendance and shift data for **{user.mention}**.")
        await update_all_panels(self.bot)

    # ── !clearall  (prefix — admin only) ──────────────────────────────────────
    @commands.command(name="clearall")
    @commands.has_permissions(administrator=True)
    async def clear_all(self, ctx: commands.Context):
        """Reset all attendance data for everyone."""
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

        # Cancel all active tasks
        for session in active_sessions.values():
            task: asyncio.Task = session.get("task")
            if task and not task.done():
                task.cancel()
                
        active_sessions.clear()
        duty_history.clear()
        await save_data()
        await ctx.send("✅ All active sessions and duty history have been cleared for everyone.")
        await update_all_panels(self.bot)

    # ── Error handlers ─────────────────────────────────────────────────────────
    @panel_slash.error
    async def panel_slash_err(self, interaction: discord.Interaction, error):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("❌ Admins only.", ephemeral=True)

    @active_slash.error
    async def active_slash_err(self, interaction: discord.Interaction, error):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("❌ Admins only.", ephemeral=True)

    @panel_prefix.error
    async def panel_prefix_err(self, ctx: commands.Context, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.")

    @active_prefix.error
    async def active_prefix_err(self, ctx: commands.Context, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.")

    @total_clockin.error
    async def total_clockin_err(self, ctx: commands.Context, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.")

    @check_user.error
    async def check_user_err(self, ctx: commands.Context, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.")
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send("⚠️ Usage: `!check @user` or `!check <user_id>`")
        elif isinstance(error, commands.UserNotFound):
            await ctx.send("❌ User not found.")

    @clear_user.error
    async def clear_user_err(self, ctx: commands.Context, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.")
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send("⚠️ Usage: `!clear @user` or `!clear <user_id>`")
        elif isinstance(error, commands.UserNotFound):
            await ctx.send("❌ User not found.")

    @clear_all.error
    async def clear_all_err(self, ctx: commands.Context, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.")

    # ── Internal helper ────────────────────────────────────────────────────────
    @staticmethod
    def _panel_embed() -> discord.Embed:
        embed = discord.Embed(
            title="🏥PILLBOX MANAGEMENT",
            description=(
                "Use the buttons below to log your duty hours.\n\n"
                "🟢 **Clock In** — Choose a city and start your shift\n"
                "🔴 **Clock Out** — End your shift · get DM summary\n"
                "📊 **Total** — Receive your full duty report via DM\n\n"
                f"> ⚠️ Clock-in auto-ends after **{AUTO_END_MINUTES} minutes** "
                "and you'll be notified."
            ),
            color=0x5865F2,
        )
        embed.set_footer(text="All responses are private (ephemeral) • Times in IST")
        return embed


# ══════════════════════════════════════════════════════════════════════════════
#  SETUP
# ══════════════════════════════════════════════════════════════════════════════

async def setup(bot: commands.Bot):
    await bot.add_cog(Panel(bot))
