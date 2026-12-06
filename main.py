import os
import discord
import traceback
import platform
from discord.ext import commands
from ErrorHandling import handler
from dotenv import load_dotenv


def check_and_create_env():
    if not os.path.exists('.env'):
        with open('.env', 'w') as env_file:
            env_file.write("COMMAND_PREFIX=!\n")
            env_file.write("TOKEN=replace-your-discord-bot-token-here\n")
            env_file.write("YOUTUBE_API_KEY=replace-your-youtube-api-key-here\n")
        print(".env file created. Please update the TOKEN and YOUTUBE_API_KEY values.")
        quit()


class PillboxBot(commands.AutoShardedBot):
    def __init__(self):
        check_and_create_env()
        load_dotenv()

        self.command_prefix_str = os.getenv('COMMAND_PREFIX', '!')
        self.token = os.getenv('TOKEN')

        intents = discord.Intents.all()

        super().__init__(
            command_prefix=self.command_prefix_str,
            intents=intents,
            help_command=None
        )

        self.tree.on_error = self.on_tree_error

    async def setup_hook(self):
        """Called once when the bot is starting up before connecting to the gateway."""
        if os.path.exists('./cogs'):
            cog_files = [f for f in os.listdir('./cogs') if f.endswith('.py')]
            for cog in cog_files:
                cog_name = f"cogs.{cog[:-3]}"
                try:
                    await self.load_extension(cog_name)
                    print(f"Loaded extension: {cog_name}")
                except Exception:
                    print(f"Failed to load {cog_name}:\n{traceback.format_exc()}")

        try:
            synced = await self.tree.sync()
            print(f"Synced {len(synced)} application command(s)")
        except Exception:
            print(f"Failed to sync application commands:\n{traceback.format_exc()}")

    async def on_tree_error(self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
        await handler.error_handler(interaction, error)

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError):
        await handler.on_command_error(ctx, error)

    async def on_ready(self):
        await self.change_presence(
            status=discord.Status.online,
            activity=discord.Activity(
                type=discord.ActivityType.playing,
                name="PILLBOX MANAGEMENT",
                state="Developing and maintaining By Kratos God",
            )
        )

        print(f"Logged in as:    {self.user} (ID: {self.user.id})")
        print(f"Discord Version: {discord.__version__}")
        print(f"Python Version:  {platform.python_version()}")
        print(f"Platform:        {platform.platform()}")
        print(f"Ready to perform as {self.user}!")

    def run(self):
        super().run(self.token, reconnect=True)


if __name__ == "__main__":
    bot = PillboxBot()
    bot.run()
