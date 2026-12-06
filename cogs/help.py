"""
cogs/help.py  ─  Custom help command

Displays all commands in the bot dynamically, grouped by their categories.
Supports both /help and !help.
"""

import discord
from discord.ext import commands
from discord import app_commands


class CustomHelpCommand(commands.MinimalHelpCommand):
    async def send_bot_help(self, mapping):
        embed = discord.Embed(
            title="✨ Bot Command Menu",
            description="Here is a list of all available commands. You can use `/` slash commands or standard `!` prefix commands.",
            color=0x2b2d31
        )

        for cog, commands_list in mapping.items():
            filtered = await self.filter_commands(commands_list, sort=True)
            if not filtered:
                continue

            cog_name = getattr(cog, "qualified_name", "Uncategorized")
            if cog_name.lower() == "help":
                continue

            emoji = "⚙️"
            if "live" in cog_name.lower():
                emoji = "🔴"
            elif "panel" in cog_name.lower():
                emoji = "🏥"
            elif "birthday" in cog_name.lower():
                emoji = "🎂"
            elif "announce" in cog_name.lower() or "text" in cog_name.lower():
                emoji = "📢"

            cmd_text = ""
            for cmd in filtered:
                desc = cmd.short_doc or "No description provided."
                cmd_text += f"`!{cmd.name}` - {desc}\n"

            if cmd_text:
                embed.add_field(name=f"{emoji} {cog_name}", value=cmd_text, inline=False)

        embed.set_footer(text="Tip: Start typing / to see interactive slash commands!")
        channel = self.get_destination()
        await channel.send(embed=embed)

    async def send_cog_help(self, cog):
        embed = discord.Embed(
            title=f"Category: {cog.qualified_name}",
            description=cog.description or "No description provided.",
            color=0x2b2d31
        )
        filtered = await self.filter_commands(cog.get_commands(), sort=True)
        for cmd in filtered:
            embed.add_field(name=f"`!{cmd.name}`", value=cmd.short_doc or "No description", inline=False)
        
        channel = self.get_destination()
        await channel.send(embed=embed)

    async def send_command_help(self, command):
        embed = discord.Embed(
            title=f"Command: {command.name}",
            description=command.help or command.description or "No description provided.",
            color=0x2b2d31
        )
        if command.aliases:
            embed.add_field(name="Aliases", value=", ".join([f"`!{a}`" for a in command.aliases]), inline=False)
            
        usage = f"!{command.name} {command.signature}"
        embed.add_field(name="Usage", value=f"`{usage}`", inline=False)

        channel = self.get_destination()
        await channel.send(embed=embed)


class HelpCog(commands.Cog, name="Help"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._original_help_command = bot.help_command
        bot.help_command = CustomHelpCommand()
        bot.help_command.cog = self

    def cog_unload(self):
        self.bot.help_command = self._original_help_command

    @app_commands.command(name="help", description="Show the list of all bot commands")
    async def slash_help(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="✨ Bot Command Menu",
            description="Here is a list of all available commands. You can use `/` slash commands or standard `!` prefix commands.",
            color=0x2b2d31
        )

        for cog_name, cog in self.bot.cogs.items():
            if cog_name.lower() == "help":
                continue

            emoji = "⚙️"
            if "live" in cog_name.lower():
                emoji = "🔴"
            elif "panel" in cog_name.lower():
                emoji = "🏥"
            elif "birthday" in cog_name.lower():
                emoji = "🎂"
            elif "announce" in cog_name.lower() or "text" in cog_name.lower():
                emoji = "📢"

            cmds = cog.get_commands()
            app_cmds = cog.get_app_commands()
            
            seen_names = set()
            cmd_lines = []
            for cmd in list(cmds) + list(app_cmds):
                if cmd.name in seen_names:
                    continue
                seen_names.add(cmd.name)
                desc = cmd.description or getattr(cmd, "short_doc", "") or "No description provided."
                cmd_lines.append(f"`/{cmd.name}` - {desc}")

            if cmd_lines:
                embed.add_field(name=f"{emoji} {cog_name}", value="\n".join(cmd_lines[:15]), inline=False)

        embed.set_footer(text="Tip: Start typing / to see interactive slash commands!")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(HelpCog(bot))
