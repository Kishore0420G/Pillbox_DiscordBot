"""
cogs/birthday.py  ─  Birthday Tracker & Daily Announcer

Configures user birthdays and automatically sends celebratory wishes at midnight IST.
"""

import asyncio
import discord
import json
import pathlib
import datetime
from datetime import timezone, timedelta
from discord.ext import commands, tasks
from discord import app_commands

# ── Indian Standard Time (UTC +5:30) ─────────────────────────────────────────
IST = timezone(timedelta(hours=5, minutes=30))
MIDNIGHT = datetime.time(hour=0, minute=0, tzinfo=IST)

DATA_FILE = pathlib.Path(__file__).parent / "birthday_data.json"

# In-memory store:
# { "birthday_channel_id": int or None, "birthdays": { user_id: { "day": int, "month": int, "year": int or None } } }
birthday_config = {
    "birthday_channel_id": None,
    "birthdays": {}
}


_birthday_lock = asyncio.Lock()


def _write_birthday_sync(data: dict):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)


async def save_data():
    async with _birthday_lock:
        data = {
            "birthday_channel_id": birthday_config["birthday_channel_id"],
            "birthdays": {
                str(uid): {
                    "day": val["day"],
                    "month": val["month"],
                    "year": val.get("year")
                }
                for uid, val in birthday_config["birthdays"].items()
            }
        }
        try:
            await asyncio.to_thread(_write_birthday_sync, data)
        except Exception as e:
            print(f"Error saving birthday data: {e}")


def load_data():
    if not DATA_FILE.exists():
        return
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        birthday_config["birthday_channel_id"] = data.get("birthday_channel_id")
        raw_bdays = data.get("birthdays", {})
        birthday_config["birthdays"] = {
            int(uid_str): {
                "day": val["day"],
                "month": val["month"],
                "year": val.get("year")
            }
            for uid_str, val in raw_bdays.items()
        }
    except Exception as e:
        print(f"Error loading birthday data: {e}")


# Load the data initially
load_data()


def days_until_birthday(day: int, month: int) -> int:
    now = datetime.datetime.now(IST)
    today = now.date()
    
    # Handle Feb 29 for non-leap years
    if month == 2 and day == 29:
        try:
            bday_this_year = datetime.date(today.year, month, day)
        except ValueError:
            bday_this_year = datetime.date(today.year, 2, 28)
    else:
        bday_this_year = datetime.date(today.year, month, day)
            
    if bday_this_year >= today:
        return (bday_this_year - today).days
    else:
        if month == 2 and day == 29:
            try:
                bday_next_year = datetime.date(today.year + 1, month, day)
            except ValueError:
                bday_next_year = datetime.date(today.year + 1, 2, 28)
        else:
            bday_next_year = datetime.date(today.year + 1, month, day)
        return (bday_next_year - today).days


def parse_date(date_str: str) -> tuple[int, int, int | None] | None:
    current_year = datetime.datetime.now(IST).year
    # Tries DD/MM/YYYY first, then DD/MM
    for fmt in ("%d/%m/%Y", "%d/%m"):
        try:
            dt = datetime.datetime.strptime(date_str.strip(), fmt)
            year = dt.year if "%Y" in fmt else None
            if year is not None and (year < 1920 or year > current_year):
                return None
            return dt.day, dt.month, year
        except ValueError:
            continue
    return None


# ══════════════════════════════════════════════════════════════════════════════
#  COG
# ══════════════════════════════════════════════════════════════════════════════

class Birthday(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.daily_birthday_check.start()

    def cog_unload(self):
        self.daily_birthday_check.cancel()

    # ── Daily midnight check ──────────────────────────────────────────────────
    @tasks.loop(time=MIDNIGHT)
    async def daily_birthday_check(self):
        await self.announce_today_birthdays()

    async def announce_today_birthdays(self):
        channel_id = birthday_config.get("birthday_channel_id")
        if not channel_id:
            return

        channel = self.bot.get_channel(channel_id)
        if not channel:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception:
                return

        now = datetime.datetime.now(IST)
        today_day = now.day
        today_month = now.month

        # Find users with birthdays today
        celebrants = []
        for uid, bday in birthday_config["birthdays"].items():
            if bday["day"] == today_day and bday["month"] == today_month:
                celebrants.append((uid, bday.get("year")))

        if not celebrants:
            return

        for uid, year in celebrants:
            user = self.bot.get_user(uid)
            if user is None:
                try:
                    user = await self.bot.fetch_user(uid)
                except Exception:
                    continue

            # Calculate age if birth year is provided
            age_str = ""
            if year:
                age = now.year - year
                age_str = f" turning **{age}**"

            embed = discord.Embed(
                title="🎉  Happy Birthday!  🎉",
                description=(
                    f"Let's wish a very Happy Birthday to {user.mention}{age_str}! 🎂🎈\n\n"
                    "Hope your day is filled with fun, laughter, and lots of happiness! "
                    "Thank you for being a valued part of our server! 💖"
                ),
                color=0xFFD700  # Gold color
            )
            embed.set_thumbnail(url=user.display_avatar.url)
            embed.set_footer(text="Have a fantastic day! 🎁✨")

            try:
                await channel.send(content=user.mention, embed=embed)
            except Exception as e:
                print(f"Failed to announce birthday for {uid}: {e}")

    # ── /setbirthday  (slash) ─────────────────────────────────────────────────
    @app_commands.command(name="setbirthday", description="Register your birthday (Format: DD/MM or DD/MM/YYYY)")
    @app_commands.describe(date="Your birthday, e.g. 25/12 or 25/12/2000")
    async def setbirthday_slash(self, interaction: discord.Interaction, date: str):
        parsed = parse_date(date)
        if not parsed:
            await interaction.response.send_message(
                "❌ Invalid format! Please use `DD/MM` (e.g. `24/09`) or `DD/MM/YYYY` (e.g. `24/09/2000`).",
                ephemeral=True
            )
            return

        day, month, year = parsed
        birthday_config["birthdays"][interaction.user.id] = {
            "day": day,
            "month": month,
            "year": year
        }
        await save_data()

        year_str = f"/{year}" if year else ""
        await interaction.response.send_message(
            f"✅ Registered your birthday as **{day:02d}/{month:02d}{year_str}**!",
            ephemeral=True
        )

    # ── !setbirthday  (prefix) ────────────────────────────────────────────────
    @commands.command(name="setbirthday")
    async def setbirthday_prefix(self, ctx: commands.Context, date: str):
        """Register your birthday (Format: DD/MM or DD/MM/YYYY)"""
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

        parsed = parse_date(date)
        if not parsed:
            await ctx.send(
                f"❌ {ctx.author.mention} Invalid format! Please use `DD/MM` or `DD/MM/YYYY`."
            )
            return

        day, month, year = parsed
        birthday_config["birthdays"][ctx.author.id] = {
            "day": day,
            "month": month,
            "year": year
        }
        await save_data()

        year_str = f"/{year}" if year else ""
        await ctx.send(
            f"✅ Registered birthday for {ctx.author.mention} as **{day:02d}/{month:02d}{year_str}**!"
        )

    # ── /removebirthday  (slash) ──────────────────────────────────────────────
    @app_commands.command(name="removebirthday", description="Remove your birthday from tracking")
    async def removebirthday_slash(self, interaction: discord.Interaction):
        if interaction.user.id not in birthday_config["birthdays"]:
            await interaction.response.send_message(
                "❌ You don't have a registered birthday.",
                ephemeral=True
            )
            return

        birthday_config["birthdays"].pop(interaction.user.id)
        await save_data()
        await interaction.response.send_message(
            "✅ Successfully removed your birthday from our database.",
            ephemeral=True
        )

    # ── !removebirthday  (prefix) ─────────────────────────────────────────────
    @commands.command(name="removebirthday")
    async def removebirthday_prefix(self, ctx: commands.Context):
        """Remove your birthday from tracking"""
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

        if ctx.author.id not in birthday_config["birthdays"]:
            await ctx.send(f"❌ {ctx.author.mention} You don't have a registered birthday.")
            return

        birthday_config["birthdays"].pop(ctx.author.id)
        await save_data()
        await ctx.send(f"✅ Successfully removed birthday details for {ctx.author.mention}.")

    # ── /birthdays  (slash) ───────────────────────────────────────────────────
    @app_commands.command(name="birthdays", description="Show upcoming birthdays in the server")
    async def birthdays_slash(self, interaction: discord.Interaction):
        embed = self._birthdays_embed()
        await interaction.response.send_message(embed=embed)

    # ── !birthdays  (prefix) ──────────────────────────────────────────────────
    @commands.command(name="birthdays")
    async def birthdays_prefix(self, ctx: commands.Context):
        """Show upcoming birthdays in the server"""
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass
        embed = self._birthdays_embed()
        await ctx.send(embed=embed)

    # ── birthdaychannel  (hybrid — admin only) ───────────────────────────────
    @commands.hybrid_command(name="birthdaychannel", description="Set the birthday announcements channel")
    @app_commands.describe(channel="The channel where birthday announcements should be posted")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def birthdaychannel_cmd(self, ctx: commands.Context, channel: discord.TextChannel):
        """Set the birthday announcements channel"""
        if ctx.message:
            try:
                await ctx.message.delete()
            except (discord.Forbidden, discord.HTTPException):
                pass

        birthday_config["birthday_channel_id"] = channel.id
        await save_data()
        await ctx.send(f"✅ Birthday announcements will now be sent in {channel.mention}!", ephemeral=True)

    # ── birthdaycheck  (hybrid — admin only) ─────────────────────────────────
    @commands.hybrid_command(name="birthdaycheck", description="Instantly check and announce birthdays for today")
    @app_commands.default_permissions(administrator=True)
    @commands.has_permissions(administrator=True)
    async def birthdaycheck_cmd(self, ctx: commands.Context):
        """Instantly check and announce birthdays for today"""
        if ctx.message:
            try:
                await ctx.message.delete()
            except (discord.Forbidden, discord.HTTPException):
                pass
        await ctx.send("🔍 Running manual birthday check...", ephemeral=True)
        await self.announce_today_birthdays()

    # ── Error handlers ─────────────────────────────────────────────────────────
    @birthdaychannel_cmd.error
    async def birthdaychannel_cmd_err(self, ctx: commands.Context, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.", ephemeral=True)
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send("⚠️ Usage: `/birthdaychannel <#channel>`", ephemeral=True)

    @birthdaycheck_cmd.error
    async def birthdaycheck_cmd_err(self, ctx: commands.Context, error):
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("❌ Admins only.", ephemeral=True)

    # ── Internal Helpers ───────────────────────────────────────────────────────
    def _birthdays_embed(self) -> discord.Embed:
        if not birthday_config["birthdays"]:
            return discord.Embed(
                title="🎂  Upcoming Birthdays",
                description="📭 No birthdays registered yet. Register yours with `/setbirthday`!",
                color=0x5865F2
            )

        # Sort birthdays by remaining days
        sorted_bdays = []
        for uid, bday in birthday_config["birthdays"].items():
            days_left = days_until_birthday(bday["day"], bday["month"])
            sorted_bdays.append((uid, bday, days_left))

        sorted_bdays.sort(key=lambda x: x[2])

        embed = discord.Embed(
            title="🎂  Upcoming Birthdays",
            description="Here are the upcoming birthdays in the server:",
            color=0x5865F2
        )

        # Show top 10 upcoming birthdays
        for uid, bday, days_left in sorted_bdays[:10]:
            try:
                # Format: 24 Sep (or 24 Sep 2000)
                months = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
                date_str = f"{bday['day']:02d} {months[bday['month']]}"
                if bday.get("year"):
                    date_str += f" {bday['year']}"
                
                days_str = f"**Today!** 🎈" if days_left == 0 else f"in **{days_left} days**"
                embed.add_field(
                    name=f"👤 <@{uid}>",
                    value=f"📅 Date: **{date_str}**\n⏱️ Time: {days_str}",
                    inline=False
                )
            except Exception:
                continue

        embed.set_footer(text="Add yours using /setbirthday or !setbirthday • Times in IST")
        return embed


# ══════════════════════════════════════════════════════════════════════════════
#  SETUP
# ══════════════════════════════════════════════════════════════════════════════

async def setup(bot: commands.Bot):
    await bot.add_cog(Birthday(bot))
