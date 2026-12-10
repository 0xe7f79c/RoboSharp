import asyncio
from typing import TYPE_CHECKING, Dict, List, Optional, Union

import asyncpg
import discord
from discord.app_commands import AppCommandError
from discord.ext import commands
from discord.ext.commands._types import Check

from cogs.utils.context import GuildContext

if TYPE_CHECKING:
    from ..bot import RSharp


class ValidStarChannel(discord.TextChannel):
    pass


MAX_FIELD_LEN = 1000
VALID_IMAGE_MIMES = (
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/webp",
)

VALID_IMAGE_ATTACHMENTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")
GIF_PROVIDERS = ("klipy.com", "giphy.com", "tenor.com", "imgur.com")
THUMBNAIL_TYPES = ("gifv", "image", "video")


class GuildStarboard:
    def __init__(self, bot: RSharp, guild_id: int, record: asyncpg.Record) -> None:
        self.bot = bot
        self.guild_id = guild_id

        if record is not None:
            self.channel_id: int = record["channel_id"]
            self.post_requirement = record["post_requirement"]
            self.created_on = record["created_on"]
            self.locked = record["locked"]
        else:
            self.channel_id: int = None

    @property
    def channel(self) -> Optional[discord.TextChannel]:
        channel = self.bot.get_channel(self.channel_id)
        if not isinstance(channel, discord.TextChannel):
            return None
        return channel

    @property
    def guild(self) -> Optional[discord.Guild]:
        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            return None
        return guild


class StarContext(GuildContext):
    starboard: GuildStarboard


def starboard_only() -> Check[StarContext]:
    async def wrapper(ctx: StarContext) -> bool:
        if ctx.guild is None:
            return False

        guild_id = ctx.guild.id
        star_cog: Starboard = ctx.bot.get_cog("Starboard")  # type: ignore
        starboard = await star_cog.get_starboard(guild_id)

        if starboard.channel is None:
            await ctx.reply(
                "\N{NO ENTRY SIGN} Could not find/access this guilds Starboard."
            )
            return False

        ctx.starboard = starboard
        return True

    return commands.check(wrapper)


class StarboardError(ValueError, AppCommandError):
    pass


class StarMessageContainer:
    def __init__(
        self, heading: str, embeds: Union[List[discord.Embed], discord.Embed]
    ) -> None:
        self.heading = heading
        self.embeds: Union[List[discord.Embed], discord.Embed] = embeds

        if isinstance(self.embeds, list):
            self.embed = self.embeds
        else:
            self.embed = [self.embeds]

    async def send_to(self, starboard: GuildStarboard) -> Optional[discord.Message]:
        channel: Optional[discord.TextChannel] = starboard.channel
        if channel:
            return await channel.send(content=self.heading, embeds=self.embed)
        else:
            return None


class Starboard(commands.Cog):
    """Dynamically updating pins for your server."""

    def __init__(self, bot: RSharp) -> None:
        self.bot = bot
        self.pool = bot.pool

        self._guild_transaction_lock: Dict[int, asyncio.Lock] = {}
        self._message_cache: Dict[int, discord.Message] = {}

    def cog_emoji(self) -> str:
        return "\N{DIZZY SYMBOL}"

    async def get_message(
        self, channel_id: int, message_id: int, *, stale: bool = False
    ) -> Optional[discord.Message]:
        """Returns or adds a message from the internal processing cache.

        Args:
            channel_id (int): The ID of the origin channel
            message_id (int): The message itselfs ID.
            stale (bool, optional): Whether or not to update the message via re-fetch. Defaults to False.

        Returns:
            Optional[discord.Message]: The `discord.Message` if successful. None otherwise.
        """
        if not stale:
            msg = self._message_cache.get(message_id)
            if msg is not None:
                return msg
        try:
            # this is better bc that way we can be a bit greedy with the api requests
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                # not cached so re-fetch
                channel = await self.bot.fetch_channel(channel_id)

            if not isinstance(channel, discord.abc.Messageable):
                return None

            message = await channel.fetch_message(message_id)  # type: ignore
        except discord.NotFound:
            return None
        except discord.Forbidden:
            return None

        self._message_cache[message_id] = message
        return message

    async def cog_command_error(self, ctx, error) -> None:
        if isinstance(error, commands.HybridCommandError):
            error = error.original
        if isinstance(error, StarboardError):
            await ctx.send(str(error))

    async def get_starboard(self, guild_id: int) -> GuildStarboard:
        query = """SELECT
                    channel_id AS "channel_id",
                    post_requirement AS "post_requirement",
                    created_on AS "created_on",
                    locked AS "locked"
                FROM Starboards WHERE guild_id=$1"""
        record = await self.pool.fetchrow(query, guild_id)
        return GuildStarboard(self.bot, guild_id, record)

    def get_emoji(self, count: int) -> str:
        """Returns an emoji associated with the provided star count.

        Args:
            count (int): The number of stars an emoji has.

        Returns:
            str: The emoji associated with the provided count.
        """
        if 4 <= count <= 7:
            return "\N{GLOWING STAR}"
        elif 8 <= count <= 11:
            return "\N{DIZZY SYMBOL}"
        elif count >= 12:
            return "\N{SPARKLES}"

        return "\N{WHITE MEDIUM STAR}"

    async def create_star_message(
        self, stars: int, message: discord.Message
    ) -> Optional[StarMessageContainer]:
        author = message.author

        if author.bot:
            await message.add_reaction("\N{NO ENTRY}")
            return None

        author_pfp_url: str = author.display_avatar.url

        heading_emoji = self.get_emoji(stars)

        original_message_id = message.id
        original_jump_url = message.jump_url

        heading = f"{heading_emoji} (ID: #{original_message_id})"

        embed = discord.Embed(url=original_jump_url)
        embed.set_author(name=author.display_name, icon_url=author_pfp_url)

        content = message.clean_content
        if len(content) > MAX_FIELD_LEN:
            content = f"{content[:MAX_FIELD_LEN]}..."

        image_urls: List[str] = []
        attachments = message.attachments
        if attachments != []:
            for attachment in attachments:
                url = attachment.url
                if (
                    len(image_urls) <= 3
                    and attachment.content_type in VALID_IMAGE_MIMES
                ):
                    image_urls.append(url)
        elif message.embeds:
            inner_embed: discord.Embed = message.embeds[0]
            if inner_embed.type in THUMBNAIL_TYPES:
                if inner_embed.image:
                    url: Optional[str] = inner_embed.image.url
                    if url:
                        image_urls.append(url)
                elif inner_embed.thumbnail:
                    url: Optional[str] = inner_embed.thumbnail.url
                    if url:
                        image_urls.append(url)

            if (
                any(p in content.lower() for p in GIF_PROVIDERS)
                and len(content.split()) == 1
            ):
                content = ""

        if content:
            embed.add_field(name="Message", value=content, inline=False)

        gallery_pieces = [embed]
        if image_urls:
            boi = image_urls[0]
            embed.set_image(url=boi)
            main_embed_url = embed.url
            for url in image_urls[1:4]:
                image_embed = discord.Embed(url=main_embed_url)
                image_embed.set_image(url=url)
                gallery_pieces.append(image_embed)

        reference = message.reference
        if reference:
            resolved = reference.resolved
            if (
                not isinstance(resolved, discord.DeletedReferencedMessage)
                and resolved is not None
            ):
                reference_author = resolved.author.display_name
                embed.add_field(
                    name="Replying to...", value=reference_author, inline=False
                )

        embed.add_field(
            name="Original message", value=f"[Jump!]({original_jump_url})", inline=False
        )
        container = StarMessageContainer(heading=heading, embeds=gallery_pieces)
        return container

    async def add_star(self, starboard: GuildStarboard, message_id: int) -> None:
        guild: Optional[discord.Guild] = starboard.guild
        if guild is None:
            return

        guild_id: int = guild.id

        if guild_id not in self._guild_transaction_lock:
            self._guild_transaction_lock[guild_id] = asyncio.Lock()

        guild_lock: asyncio.Lock = self._guild_transaction_lock[guild_id]
        async with guild_lock:
            # check if the starboard itself is locked
            if starboard.locked:
                return

            async with self.bot.pool.acquire(timeout=50.0) as connection:
                # perform transaction
                await self._add_star(
                    starboard, message_id, guild_id, connection=connection
                )

    async def remove_star(self, starboard: GuildStarboard, message_id: int) -> None:
        guild: Optional[discord.Guild] = starboard.guild
        if guild is None:
            return

        guild_id: int = guild.id

        if guild_id not in self._guild_transaction_lock:
            self._guild_transaction_lock[guild_id] = asyncio.Lock()

        guild_lock: asyncio.Lock = self._guild_transaction_lock[guild_id]
        async with guild_lock:
            # if its locked dont do anything
            if starboard.locked:
                return

            async with self.bot.pool.acquire(timeout=50.0) as connection:
                # perform transaction
                await self._remove_star(
                    starboard, message_id, guild_id, connection=connection
                )

    async def _add_star(
        self, starboard: GuildStarboard, message_id: int, guild_id: int, *, connection
    ) -> None:
        """Creates a new starboard entry.

        Args:
            starboard (GuildStarboard): The Starboard channel for the guild.
            message_id (int): The message ID to be tracked
            guild_id (int): The Guild ID the starboard resides in
        """

    async def _remove_star(
        self, starboard: GuildStarboard, message_id: int, guild_id: int, *, connection
    ) -> None:
        """Removes a star from an entry, or deletes the entry itself under threshold contraints.

        Args:
            starboard (GuildStarboard): The Starboard channel for the guild.
            message_id (int): The message ID to be tracked
            guild_id (int): The Guild ID the starboard resides in
        """


async def setup(bot: RSharp) -> None:
    await bot.add_cog(Starboard(bot))
