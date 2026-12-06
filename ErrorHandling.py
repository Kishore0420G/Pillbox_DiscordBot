import datetime
import traceback
import discord
from discord.ext import commands


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class ErrorHandling:
    async def send_reply(self, interaction: discord.Interaction, msg: str):
        content = f"{interaction.user.mention} {msg}"
        try:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    content,
                    ephemeral=True,
                    delete_after=15
                )
            else:
                await interaction.followup.send(
                    content,
                    ephemeral=True
                )
        except (discord.HTTPException, discord.InteractionResponded):
            try:
                if interaction.channel:
                    await interaction.channel.send(content, delete_after=15)
            except discord.HTTPException:
                pass

    async def error_handler(self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
        if isinstance(error, discord.app_commands.errors.CommandInvokeError):
            print(f"[AppCommand Error] Invoke error in '{interaction.command.name if interaction.command else 'Unknown'}': {error}")
            await self.send_reply(interaction, "An error occurred while executing this command. Please try again.")
            return

        elif isinstance(error, (discord.app_commands.errors.TransformerError, discord.app_commands.errors.TranslationError)):
            await self.send_reply(interaction, "Failed to parse command arguments. Please verify your input.")
            return

        elif isinstance(error, discord.app_commands.errors.NoPrivateMessage):
            await self.send_reply(interaction, "This command cannot be used in direct messages.")
            return

        elif isinstance(error, (discord.app_commands.errors.MissingRole, discord.app_commands.errors.MissingAnyRole, discord.app_commands.errors.MissingPermissions)):
            await self.send_reply(interaction, "You do not have permission to perform this action.")
            return

        elif isinstance(error, discord.app_commands.errors.CommandOnCooldown):
            await self.send_reply(interaction, f"This command is on cooldown. Please wait {error.retry_after:.1f}s.")
            return

        elif isinstance(error, discord.app_commands.errors.CommandNotFound):
            await self.send_reply(interaction, "Command not found.")
            return

        elif isinstance(error, (discord.errors.NotFound, discord.errors.InteractionResponded)):
            pass

        else:
            print(f"[AppCommand Error] Unhandled error: {error}")
            traceback.print_exception(type(error), error, error.__traceback__)

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError):
        # Allow commands with local error handlers to handle themselves
        if hasattr(ctx.command, 'on_error'):
            return

        error = getattr(error, 'original', error)

        if isinstance(error, commands.CommandNotFound):
            return

        if isinstance(error, commands.MissingPermissions):
            await ctx.send(f"❌ {ctx.author.mention} You don't have permission to use this command.", delete_after=15)
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(f"⚠️ {ctx.author.mention} Missing argument: `{error.param.name}`.", delete_after=15)
        elif isinstance(error, commands.CommandOnCooldown):
            await ctx.send(f"⏳ {ctx.author.mention} Command is on cooldown. Try again in {error.retry_after:.1f}s.", delete_after=15)
        else:
            print(f"[Prefix Command Error] in '{ctx.command}': {error}")
            traceback.print_exception(type(error), error, error.__traceback__)


handler = ErrorHandling()