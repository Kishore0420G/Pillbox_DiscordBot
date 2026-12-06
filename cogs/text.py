import discord
from discord.ext import commands
from discord import app_commands


class TextCog(commands.Cog, name="Announcements"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="a")
    @commands.has_permissions(manage_messages=True)
    async def echo_announce(self, ctx: commands.Context, *, message: str):
        """
        Deletes the user's command message and makes the bot send the text.
        Example: !a hi -> Deletes "!a hi" and bot sends "hi"
        """
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass
        await ctx.send(message)

    @app_commands.command(name="announce", description="Send an announcement message as the bot")
    @app_commands.describe(message="The message to announce", channel="Optional channel to send to (default: current channel)")
    @app_commands.default_permissions(manage_messages=True)
    async def slash_announce(self, interaction: discord.Interaction, message: str, channel: discord.TextChannel | None = None):
        target_channel = channel or interaction.channel
        if not target_channel:
            await interaction.response.send_message("❌ Could not determine target channel.", ephemeral=True)
            return

        try:
            await target_channel.send(message)
            await interaction.response.send_message(f"✅ Announcement sent in {target_channel.mention}!", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to send messages in that channel.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(TextCog(bot))
