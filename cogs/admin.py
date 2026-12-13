import re
from itertools import batched
from typing import TYPE_CHECKING, List, Optional, Set, Tuple

import asyncpg
import discord
from discord.app_commands import AppCommandError
from discord.ext import commands

from bot import GuildContext

if TYPE_CHECKING:
    from ..bot import RSharp


class AdminError(ValueError, AppCommandError):
    pass


EMOJI_PER_PAGE = 4
EMOJI_REGEX = re.compile(r"<a?:\w+:(\d+)>")


class EmojiOrIDConverter(commands.Converter[discord.PartialEmoji]):
    async def convert(
        self, ctx: commands.Context, argument: str
    ) -> discord.PartialEmoji:
        if argument.isdigit():
            return discord.PartialEmoji(name="unknown", id=int(argument))
        return await commands.PartialEmojiConverter().convert(ctx, argument)


class BannedEmojiConfig:
    def __init__(
        self, bot: RSharp, guild_id: int, emoji_id: int, record: asyncpg.Record
    ) -> None:
        self.guild_id = guild_id
        self.emoji_id = emoji_id

        self.bot = bot

        if record is not None:
            self.reason = record[0]
        else:
            self.channel = None

    @property
    def emoji(self) -> Optional[discord.Emoji]:
        emoj = self.bot.get_emoji(self.emoji_id)
        return emoj


class BanEmojiPages(discord.ui.View):
    def __init__(
        self,
        author_id: int,
        record_list: List[BannedEmojiConfig],
        *,
        timeout=180,
    ):
        super().__init__(timeout=timeout)
        self.embed = discord.Embed(
            title="Currently banned emojis", color=discord.Color.og_blurple()
        )
        self.author_id = author_id

        # ghetto pagination but idgaf
        self.pages = (
            list(batched(record_list, n=EMOJI_PER_PAGE))
            if record_list
            else [()]
        )
        self.num_pages = len(self.pages)
        self.current_page = 0

        self.form_page()

    def form_page(self) -> None:
        self.embed.clear_fields()
        self.embed.title = f"Page: {self.current_page + 1}/{self.num_pages}"

        if not self.pages or not self.pages[self.current_page]:
            self.embed.description = "No emojis."
            return

        for content in self.pages[self.current_page]:
            emoji_id = content.emoji_id
            reason = content.reason
            if reason is None:
                reason = "No reason given."
            self.embed.add_field(
                name=f"ID: `{emoji_id}`",
                value=f"Reason: `{reason}`",
                inline=False,
            )

    @discord.ui.button(label="<<")
    async def back_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.current_page > 0:
            self.current_page -= 1
            self.form_page()
            await interaction.response.edit_message(embed=self.embed)
        else:
            await interaction.response.defer()

    @discord.ui.button(label=">>")
    async def next_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.current_page < self.num_pages - 1:
            self.current_page += 1
            self.form_page()
            await interaction.response.edit_message(embed=self.embed)
        else:
            await interaction.response.defer()

    async def interaction_check(
        self, interaction: discord.Interaction
    ) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.followup.send(
                "I did not ask you.", ephemeral=True
            )
            return False
        return True


class Admin(commands.Cog):
    """Moderation tools for your discord server."""

    def __init__(self, bot: RSharp) -> None:
        self.bot = bot
        self.pool = self.bot.pool

    def cog_emoji(self) -> str:
        return "\N{INPUT SYMBOL FOR NUMBERS}"

    async def cog_command_error(self, ctx, error):
        if isinstance(error, Exception):
            error = error.original
            if isinstance(error, AdminError):
                return await ctx.send(str(error))
            elif isinstance(error, asyncpg.DataError):
                return await ctx.send("The provided value is too big.")

    async def get_default_role(self, guild_id: int) -> Optional[discord.Role]:
        """Returns the Guilds default role."""
        async with self.pool.acquire() as conn:
            query = (
                """SELECT role_id FROM GuildDefaultRole WHERE guild_id = $1"""
            )
            record: asyncpg.Record = await conn.fetchrow(query, guild_id)

            if record is None:
                return None

            role_id: int = record[0]
            guild = self.bot.get_guild(guild_id)
            role: discord.Role | None = guild.get_role(role_id)

            if role is None:
                return None

            return role

    async def get_banned_ids(self, guild_id: int) -> Set[int]:
        """Fetches the banned ID's from the database."""
        rows = await self.pool.fetch(
            "SELECT emoji_id FROM BannedEmoji WHERE guild_id=$1", guild_id
        )
        return {row["emoji_id"] for row in rows}

    async def get_banned_emoji_info(
        self, emoji_id: int, guild_id: int
    ) -> Optional[BannedEmojiConfig]:
        async with self.pool.acquire() as conn:
            query = """SELECT
                        reason AS "reason"
                        FROM BannedEmoji
                        WHERE guild_id=$1
                        AND emoji_id=$2"""
            record: asyncpg.Record = await conn.fetchrow(
                query, guild_id, emoji_id
            )

            if record is None:
                # no banned emoji
                return None

            conf = BannedEmojiConfig(self.bot, guild_id, emoji_id, record)
            return conf

    async def grab_emojis(self, guild_id: int) -> Optional[List[Tuple[int]]]:
        query = (
            """SELECT reason, emoji_id FROM BannedEmoji WHERE guild_id=$1"""
        )
        record = await self.pool.fetch(query, guild_id)

        if record is None or record == []:
            return None

        emojis = []
        for data in record:
            emoji_id = data[1]
            reason = data[0]

            info = (emoji_id, reason)
            emojis.append(info)

        if emojis == []:
            return None

        return emojis

    @commands.hybrid_group(name="emojis")
    @commands.has_permissions(manage_messages=True)
    async def emoji(self, ctx: GuildContext):
        """Commands to manage emojis.
        Args:
            ctx (GuildContext): _description_
        """

    @emoji.command()
    @commands.has_permissions(manage_messages=True)
    async def ban(
        self,
        ctx: GuildContext,
        emoji: discord.PartialEmoji = commands.parameter(
            converter=EmojiOrIDConverter
        ),
        *,
        reason: str = "No reason provided.",
    ) -> None:
        """Bans an emoji from the server."""
        emoji_id = emoji.id
        if emoji_id is None:
            raise AdminError("\N{WHITE QUESTION MARK ORNAMENT} Unknown emoji.")

        if emoji_id <= 0:
            raise AdminError(
                "\N{WHITE QUESTION MARK ORNAMENT} Emoji ID must be a valid positive number."
            )

        config = await self.get_banned_emoji_info(emoji_id, ctx.guild.id)
        if config is not None:
            await ctx.reply(f"Emoji ID `{emoji_id}` is already banned.")
            return

        query = """
            INSERT INTO BannedEmoji (emoji_id, guild_id, reason)
            VALUES ($1, $2, $3)
            ON CONFLICT (emoji_id, guild_id) DO NOTHING
        """
        try:
            async with self.pool.acquire() as conn:
                await conn.execute(query, emoji_id, ctx.guild.id, reason)
        except Exception:
            await ctx.reply("An internal error occurred.")
            return
        await ctx.reply(f"Banned emoji ID: `{emoji_id}`")

    @emoji.command()
    @commands.has_permissions(manage_messages=True)
    async def bans(self, ctx: GuildContext) -> None:
        """Lists the currently banned emojis."""

        query = (
            """SELECT reason, emoji_id FROM BannedEmoji WHERE guild_id=$1"""
        )
        record = await self.pool.fetch(query, ctx.guild.id)

        if record is None or record == []:
            return await ctx.reply(
                "\N{WHITE QUESTION MARK ORNAMENT} You have not banned any emojis for this server."
            )  # type: ignore

        converted_record = []
        for data in record:
            emoji_id = data["emoji_id"]
            config = BannedEmojiConfig(self.bot, ctx.guild.id, emoji_id, data)
            converted_record.append(config)

        view = BanEmojiPages(ctx.author.id, converted_record)
        await ctx.send(view=view, embed=view.embed)

    @emoji.command()
    @commands.has_permissions(manage_messages=True)
    async def unban(self, ctx: GuildContext, emoji_id: str) -> None:
        """Lifts the ban placed on an emoji.

        Args:
            emoji_id (str): The Emoji ID to ban.
        """
        guild_id = ctx.guild.id

        # sigh
        try:
            emoji_id = int(emoji_id)
        except ValueError:
            raise AdminError(
                "\N{WHITE QUESTION MARK ORNAMENT} Emoji ID must be a number."
            )

        emoji = await self.get_banned_emoji_info(emoji_id, guild_id)
        if not hasattr(emoji, "reason"):
            return await ctx.send(
                "\N{WHITE QUESTION MARK ORNAMENT} That emoji ID is not banned."
            )

        async with self.pool.acquire(timeout=200) as conn:
            msg = f"Emoji ID: `{emoji_id}`"
            msg += f"Reason: `{emoji.reason}`"

            try:
                query = """DELETE FROM BannedEmoji WHERE guild_id=$1 AND emoji_id=$2"""
                await conn.execute(query, guild_id, emoji_id)
                return await ctx.reply(f"Unbanned Emoji ID: {emoji_id}.")
            except Exception:
                return await ctx.reply("An internal error occured.")

    @commands.Cog.listener()
    async def on_message(self, msg: discord.Message) -> None:
        if msg.guild is None or msg.author.bot:
            return

        used = {int(m) for m in EMOJI_REGEX.findall(msg.content)}
        if not used:
            return

        banned = await self.get_banned_ids(msg.guild.id)
        if banned.isdisjoint(used):
            # the banned emoji was not used
            return

        try:
            await msg.delete()
        except (discord.Forbidden, discord.NotFound):
            pass

    @commands.Cog.listener()
    async def on_raw_reaction_add(
        self, payload: discord.RawReactionActionEvent
    ) -> None:
        if payload.guild_id is None or payload.user_id == self.bot.user.id:
            return

        emoji_id = payload.emoji.id
        if emoji_id is None:
            return

        banned = await self.grab_emojis(payload.guild_id)
        if not banned or emoji_id not in {e[0] for e in banned}:
            # emoji ID was unicode, we cant ban this
            return

        channel = self.bot.get_partial_messageable(
            payload.channel_id, guild_id=payload.guild_id
        )
        message = channel.get_partial_message(payload.message_id)

        try:
            await message.remove_reaction(
                payload.emoji, discord.Object(payload.user_id)
            )
        except (discord.Forbidden, discord.NotFound):
            pass


async def setup(bot: RSharp) -> None:
    await bot.add_cog(Admin(bot=bot))
