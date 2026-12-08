from typing import TYPE_CHECKING, Dict, Optional, Tuple

import asyncpg
import discord
from discord.app_commands import AppCommandError
from discord.ext import commands, tasks
from discord.ext.commands._types import Check

from cogs.utils.context import GuildContext

if TYPE_CHECKING:
    from ..bot import RSharp


class ValidStarChannel(discord.TextChannel):
    pass


MAX_FIELD_LEN = 120
ALLOWED_MIMES = ['image/jpeg', 'image/webp', 'image/png', 'image/gif']
VALID_IMAGE_ATTACHMENTS = ('.jpg', '.jpeg', '.png', '.webp', '.gif')
UNKNOWN_ICON_URL = 'https://media1.giphy.com/media/v1.Y2lkPTc5MGI3NjExcGt0eHB6azZzdGVnb2l6Y3NwcW14MHI4bWNua2tpc2ZhNG9ranRiaiZlcD12MV9pbnRlcm5hbF9naWZfYnlfaWQmY3Q9cw/YhxdbIJZHVHMDmyHJp/giphy.gif'


class GuildStarboard:
    def __init__(self, bot: RSharp, guild_id: int, record: asyncpg.Record) -> None:
        self.bot = bot
        self.guild_id = guild_id

        if record is not None:
            self.channel_id = record['channel_id']
            self.post_requirement = record['post_requirement']
            self.created_on = record['created_on']
            self.locked = record['locked']
        else:
            self.channel_id = None

    @property
    def channel(self) -> Optional[discord.TextChannel]:
        channel = self.bot.get_channel(self.channel_id)
        if not isinstance(channel, discord.TextChannel):
            return None
        return channel


class StarContext(GuildContext):
    starboard: GuildStarboard


def starboard_only() -> Check[StarContext]:
    async def wrapper(ctx: StarContext) -> bool:
        if ctx.guild is None:
            return False

        guild_id = ctx.guild.id
        star_cog: Starboard = ctx.bot.get_cog('Starboard')
        starboard = await star_cog.get_starboard(guild_id)

        if starboard.channel is None:
            await ctx.reply('\N{NO ENTRY SIGN} Could not find/access this guilds Starboard.')
            return False

        ctx.starboard = starboard
        return True

    return commands.check(wrapper)


class StarboardError(ValueError, AppCommandError):
    pass


class Starboard(commands.Cog):
    """Dynamically updating pins for your server."""

    def __init__(self, bot: RSharp) -> None:
        self.bot = bot
        self.pool = bot.pool

        # message id -> message
        self.message_cache: Dict[int, discord.Message] = {}
        self.clear_message_cache_loop.start()

    def cog_emoji(self) -> str:
        return '\N{DIZZY SYMBOL}'

    async def cog_command_error(self, ctx, error) -> None:
        if isinstance(error, commands.HybridCommandError):
            error = error.original
        if isinstance(error, StarboardError):
            await ctx.send(str(error))

    @tasks.loop(minutes=60, count=None)
    async def clear_message_cache_loop(self) -> None:
        self.message_cache.clear()

    async def get_starboard(self, guild_id: int) -> GuildStarboard:
        query = """SELECT
                    channel_id AS "channel_id",
                    post_requirement AS "post_requirement",
                    created_on AS "created_on",
                    locked AS "locked"
                FROM Starboards WHERE guild_id=$1"""
        record = await self.pool.fetchrow(query, guild_id)
        return GuildStarboard(self.bot, guild_id, record)

    def get_emoji(self, stars: int) -> str:
        if 0 <= stars < 3:
            return '\N{WHITE MEDIUM STAR}'
        elif 3 <= stars < 6:
            return '\N{GLOWING STAR}'
        elif 6 <= stars < 9:
            return '\N{DIZZY SYMBOL}'

        return '\N{SPARKLES}'

    def get_color_brightness(self, stars: int) -> discord.Color:
        start = (255, 244, 170)
        end = (255, 140, 30)

        half = 10
        t = stars / (stars + half)

        r, g, b = (int(start[i] + (end[i] - start[i]) * t) for i in range(3))
        return discord.Color.from_rgb(r, g, b)

    async def get_message(self, channel_id: int, message_id: int, *, acknowledged: bool = False) -> Optional[discord.Message]:
        if not acknowledged:
            msg = self.message_cache.get(message_id)
            if msg is not None:
                return msg
        try:
            channel = await self.bot.fetch_channel(channel_id)
            message = await channel.fetch_message(message_id)
        except discord.NotFound:
            return None

        self.message_cache[message_id] = message
        return message

    def handle_message_length(self, clean_content: str, jump_url: str) -> str:
        if len(clean_content) > MAX_FIELD_LEN:
            content = f'{clean_content[0:MAX_FIELD_LEN]}'
            content += f'[...]({jump_url})'
            return content
        else:
            return clean_content

    def handle_attachment(self, message: discord.Message, embed: discord.Embed, *, reply: bool = False):
        if not message.attachments:
            return

        first = message.attachments[0]
        mime = (first.content_type or '').split(';')[0].lower()
        is_image = mime in ALLOWED_MIMES or first.filename.lower().endswith(VALID_IMAGE_ATTACHMENTS)

        if is_image:
            label = 'Image'
            if reply:
                label = 'Image (On the original msesage)'

            embed.add_field(name=label, value=f'[Download]({first.url})', inline=False)
            if not embed.image:
                embed.set_image(url=first.url)
        else:
            embed.add_field(name='File', value=f'[View content]({message.jump_url})', inline=False)

        # count the remaining pieces of the attachment list
        attachment_len = len(message.attachments)
        if attachment_len > 1:
            boi = len(message.attachments) - 1
            embed.add_field(name='More attachments', value=f'+{boi} more on [original message]({message.jump_url})', inline=False)

    def parse_metadata(self, message: discord.Message, embed: discord.Embed):
        self.handle_attachment(message, embed)

        if message.clean_content:
            clean_msg = self.handle_message_length(message.clean_content, message.jump_url)
            embed.add_field(name='Message', value=clean_msg, inline=False)

        if message.message_snapshots:
            first = message.message_snapshots[0]
            fwd_content = self.handle_message_length(first.content, message.jump_url)
            cached_msg = first.cached_message

            if cached_msg is not None:
                origin = cached_msg.guild.name if cached_msg.guild else 'Direct Message'
                embed.add_field(name='From...', value=f'[{origin}]({cached_msg.jump_url})', inline=False)
                embed.add_field(name='Original author', value=cached_msg.author.name, inline=False)
                if fwd_content:
                    embed.add_field(name='Message', value=fwd_content, inline=False)
                self.handle_attachment(cached_msg, embed)
            elif fwd_content:
                embed.add_field(name='(Forwarded) Message', value=fwd_content, inline=False)

        ref = message.reference
        if ref and ref.resolved and not isinstance(ref.resolved, discord.DeletedReferencedMessage):
            resolved = ref.resolved
            reply_target = 'Themselves' if resolved.author.id == message.author.id else resolved.author.name
            embed.add_field(name='Replying to...', value=reply_target, inline=False)

            if not resolved.embeds:
                src_msg = self.handle_message_length(resolved.clean_content, resolved.jump_url)
                if src_msg:
                    embed.add_field(name='Source', value=f'> {src_msg}', inline=False)
            self.handle_attachment(resolved, embed, reply=True)

    async def create_star_message(self, message: discord.Message, stars: int) -> Tuple[str, discord.Embed, discord.ui.View]:
        embed_col = self.get_color_brightness(stars)
        embed = discord.Embed(color=embed_col)

        display_emoji = self.get_emoji(stars)
        heading = f'{display_emoji} {stars} | {message.channel.mention}'

        author_name = message.author.name
        author_icon: Optional[discord.Asset] = message.author.avatar
        if author_icon is None:
            embed.set_author(name=author_name, icon_url=UNKNOWN_ICON_URL)
        else:
            embed.set_author(name=author_name, icon_url=author_icon.url)

        self.parse_metadata(message, embed)

        button = discord.ui.Button(
            style=discord.ButtonStyle.green,
            label='Jump to message',
            url=message.jump_url,
        )

        view = discord.ui.View(timeout=None)
        view.add_item(button)
        return (heading, embed, view)

    async def add_star(self, payload: discord.RawReactionActionEvent) -> None:
        if str(payload.emoji) != '\N{WHITE MEDIUM STAR}':
            return

        starboard = await self.get_starboard(payload.guild_id)
        starboard_channel = starboard.channel
        if starboard_channel is None:
            raise StarboardError('\N{NO ENTRY} Starboard not found.')

        perms = starboard_channel.permissions_for(starboard_channel.guild.me)
        if not (perms.send_messages and perms.read_messages):
            # no permissions
            # exit out
            return

        try:
            message = await self.get_message(payload.channel_id, payload.message_id, acknowledged=True)

            if message is None:
                raise StarboardError('\N{WARNING SIGN} The message was deleted.')

        except discord.Forbidden:
            raise StarboardError('\N{NO ENTRY SIGN} Permission error: Could not find message.')

        stars = 0
        for reaction in message.reactions:
            if str(reaction.emoji) == '\N{WHITE MEDIUM STAR}':
                stars = reaction.count
                break

        if starboard.locked:
            raise StarboardError('\N{NO ENTRY SIGN} Starboard is locked.')

        if stars < starboard.post_requirement:
            return

        query = """
            WITH entry AS (
                INSERT INTO StarEntry (message_id, guild_id, author_id, total_stars)
                VALUES ($1, $2, $3, $5)
                ON CONFLICT (message_id) DO UPDATE SET total_stars = $5
                RETURNING message_id, bot_message_id
            ),
            starer AS (
                INSERT INTO Starer (user_id, message_id, guild_id)
                SELECT $4, message_id, $2 FROM entry
                ON CONFLICT DO NOTHING
                RETURNING 1
            )
            SELECT entry.bot_message_id, EXISTS (SELECT 1 FROM starer) AS boi
            FROM entry
        """

        async with self.pool.acquire(timeout=10) as conn:
            record = await conn.fetchrow(
                query,
                payload.message_id,
                payload.guild_id,
                payload.message_author_id,
                payload.user_id,
                stars,
                timeout=5,
            )

        if not record['boi']:
            return

        bot_message_id = record['bot_message_id']
        heading, embed, view = await self.create_star_message(message, stars)

        if bot_message_id is not None:
            try:
                bot_entry_message = await self.get_message(starboard_channel.id, bot_message_id)
                if bot_entry_message is None:
                    # prob deleted
                    # just leave here in that case
                    return
                await bot_entry_message.edit(content=heading, embed=embed, view=view)
            except discord.HTTPException:
                pass
            return

        bot_message = await starboard_channel.send(content=heading, embed=embed, view=view)
        try:
            result = await self.pool.execute(
                'UPDATE StarEntry SET bot_message_id = $1 WHERE message_id = $2 AND bot_message_id IS NULL',
                bot_message.id,
                message.id,
                timeout=10,
            )
        except Exception:
            await bot_message.delete()
            return

        if result == 'UPDATE 0':
            # cheap fix in the rare case of a race condition
            # ...this entire method may need to be rewritten...
            await bot_message.delete()

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        chan = await self.bot.fetch_channel(payload.channel_id)
        msg = await chan.fetch_message(payload.message_id)
        self.message_cache.update({payload.message_id: msg})
        await self.add_star(payload)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id is None:
            return

        starboard = await self.get_starboard(payload.guild_id)
        channel = starboard.channel
        if channel is None:
            return

        self.message_cache.pop(payload.message_id, None)
        if payload.channel_id == channel.id:
            query = """
            WITH removed AS (
                DELETE FROM StarEntry WHERE bot_message_id = $1 RETURNING message_id
            ) DELETE FROM Starer WHERE message_id IN (SELECT message_id FROM removed)
            """
            await self.pool.execute(
                query,
                payload.message_id,
                timeout=10,
            )
            return

        # the original message was deleted
        # im not gonna hold you gang ive been copying straight from pgadmin4
        query = """
        WITH removed AS (
            DELETE FROM StarEntry WHERE message_id = $1 RETURNING bot_message_id
        ),
        starers AS (
            DELETE FROM Starer WHERE message_id = $1
        )
        SELECT bot_message_id FROM removed
        """
        record = await self.pool.fetchrow(
            query,
            payload.message_id,
            timeout=10,
        )

        if record is None or record['bot_message_id'] is None:
            return

        bot_message_id = record['bot_message_id']

        # immediately remove from the cache
        self.message_cache.pop(bot_message_id, None)
        try:
            await channel.get_partial_message(bot_message_id).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            return

    @commands.hybrid_group(fallback='create')
    @commands.has_permissions(manage_guild=True)
    async def starboard(
        self,
        ctx: GuildContext,
        category: discord.CategoryChannel,
        *,
        channel_name: str = 'starboard',
    ) -> None:
        """Creates a new starboard under a specific category."""
        await ctx.defer()

        guild_id = ctx.guild.id
        starboard = await self.get_starboard(guild_id)
        if hasattr(starboard, 'locked'):
            if starboard.channel is None:
                confirmation = await ctx.confirm(
                    'The Starboard channel was deleted. Would you like to start over?',
                    '\N{WHITE QUESTION MARK ORNAMENT} Could not find Starboard',
                )

                if confirmation is False:
                    await ctx.reply('\N{WHITE QUESTION MARK ORNAMENT} Starboard creation aborted.')
                    return
                elif confirmation is None:
                    await ctx.reply('You took too long. Aborted.')
                    return

                query = """DELETE FROM Starboards WHERE guild_id=$1"""
                await self.pool.execute(query, guild_id)
            else:
                await ctx.reply(f'It looks like you already have a Starboard for this server: {starboard.channel.mention}...')
                return
        try:
            default_role = await ctx.default_role()

            overwrites = {
                ctx.me: discord.PermissionOverwrite(
                    view_channel=True,
                    manage_messages=True,
                    send_messages=True,
                    read_messages=True,
                    pin_messages=True,
                ),
                default_role: discord.PermissionOverwrite(
                    view_channel=True,
                    manage_messages=False,
                    send_messages=False,
                    pin_messages=False,
                ),
            }

            starboard_channel = await ctx.guild.create_text_channel(
                channel_name,
                reason=f'\N{DIZZY SYMBOL} Starboard created by: {ctx.author.name}. (ID: #{ctx.author.id})',
                overwrites=overwrites,
                category=category,
            )

            try:
                query = """INSERT INTO Starboards (guild_id, channel_id) VALUES (
                        $1,
                        $2
                )"""
                await self.pool.execute(query, guild_id, starboard_channel.id)
                await ctx.reply(f'\N{DIZZY SYMBOL} Starboard creation successful: {starboard_channel.mention}')

            except Exception:
                await ctx.reply('An unkown error occured.')
                return

        except discord.Forbidden:
            await ctx.reply('\N{WHITE QUESTION MARK ORNAMENT} I do not have enough permissions to create this channel.')
            return

        except StarboardError:
            return

        except Exception:
            await ctx.reply('An unknown error occured.')
            return

    @commands.has_permissions(manage_guild=True)
    @starboard.group(name='threshold', invoke_without_command=True)
    @starboard_only()
    async def _threshold(self, ctx: StarContext) -> None:
        """Shows many \N{WHITE MEDIUM STAR}'s a message needs."""
        await ctx.defer()
        starboard = ctx.starboard
        await ctx.reply(f"A message needs: {starboard.post_requirement} \N{WHITE MEDIUM STAR}'s to become a Starboard post.")

    @_threshold.command()
    @commands.has_permissions(manage_guild=True)
    @starboard_only()
    async def set(self, ctx: StarContext, amount: int):
        """Sets the starboard threshold to a new value."""
        if amount > 50:
            return await ctx.reply('\N{WHITE QUESTION MARK ORNAMENT} The requirement must be a reasonable amount.')

        starboard = ctx.starboard
        if starboard.post_requirement == amount:
            return await ctx.reply(
                f"\N{WHITE QUESTION MARK ORNAMENT} The provided threshold is already set to {amount} \N{WHITE MEDIUM STAR}'s"
            )

        query = """UPDATE Starboards SET post_requirement=$1 WHERE guild_id=$2"""
        await self.pool.execute(query, amount, ctx.guild.id)
        starboard.post_requirement = amount
        return await ctx.reply(f"\N{OK HAND SIGN} Requirement changed to: {amount} \N{WHITE MEDIUM STAR}'s")

    @starboard.command()
    @starboard_only()
    @commands.has_permissions(manage_guild=True)
    async def lock(self, ctx: StarContext) -> None:
        """
        Locks the Starboard.
        """
        await ctx.defer()

        starboard = ctx.starboard

        if starboard.locked:
            raise StarboardError('\N{WHITE QUESTION MARK ORNAMENT} Starboard is already locked.')

        query = """UPDATE Starboards SET locked=$1 WHERE guild_id=$2"""
        await self.pool.execute(query, True, ctx.guild.id)
        starboard.locked = True
        await ctx.reply('Starboard locked.')

    @starboard.command()
    @starboard_only()
    @commands.has_permissions(manage_guild=True)
    async def unlock(self, ctx: StarContext) -> None:
        """
        Unlocks the Starboard.
        """
        await ctx.defer()

        starboard = ctx.starboard

        if not starboard.locked:
            raise StarboardError('\N{WHITE QUESTION MARK ORNAMENT} The starboard is already unlocked.')

        query = """UPDATE Starboards SET locked=$1 WHERE guild_id=$2"""
        await self.pool.execute(query, False, ctx.guild.id)
        starboard.locked = False
        await ctx.reply('Starboard unlocked.')


async def setup(bot: RSharp) -> None:
    await bot.add_cog(Starboard(bot))
