"""MXP (MUD eXtension Protocol) line parsing.

MXP is telnet option 91. Servers that offer it send ``IAC WILL MXP`` and then mark
their lines with a line-mode escape, ``ESC [ N z``, which says how the rest of the
line is to be read:

====  ==================================================================
0     open line: only the open tags below may appear
1     secure line: every tag may appear (until the newline)
2     locked line: no tags at all; the text is verbatim
3     reset: close everything, back to open
4     the next tag only is secure, wherever on the line it stands
5-7   lock open, secure or locked as the new default
====  ==================================================================

A ``4`` at the head of a line marks the tag after it and no more. Partway through a line it marks
one tag too, but not the tags that make this client ask for a login, define the variables its own
links expand into, or put a picture on the screen: those keep needing a secure *line*, because a
mark on one tag is not the promise a whole line is. ``1`` and ``5``-``7`` partway through a line
are still ignored, since they would make everything after them secure, and a player who got an
escape into their own words could otherwise decide how the rest of the line is read.

The distinction is a security one, not a formatting one: players can get text into
open lines (chat, channels, their own names), so a client must never act on a
secure tag that arrives on an open line -- a player could otherwise make another
player's client play sounds, follow links or ask for their password.

Two rules keep the text trustworthy, and they are the whole point of this module
given that servers only see a benefit once nothing leaks:

* every tag is removed from the text, whether or not this client acts on it, and
* an unclosed tag is forgotten at the newline (open tags) or on a reset (all).

What this client acts on: line breaks (``<BR>``, ``<SBR>``, ``<P>``, ``<NOBR>``),
``<SOUND>``/``<MUSIC>`` cues, ``<IMAGE>``/``<IMG>`` (recorded so a window can show one, and a
text client can at least offer it as a link), MUD-defined variables (``<!ENTITY>``, ``<VAR>``
and ``&name;``), and the ``<VERSION>``/``<SUPPORT>`` handshake.
Everything else is parsed, stripped and ignored -- including ``<SEND>``/``<A>`` links, which
are recorded so a later window can make them reachable without a mouse, but not acted on
here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from urllib.parse import urlparse

from genericmud.model.buffer import Link
from genericmud.protocol.entities import HTML_ENTITIES
from genericmud.protocol.marks import (
    IMAGE_MARK,
    LINK_MARK_COUNT,
    has_marks,
    is_link_mark,
    lift_marks,
    link_mark,
    remap_through_edits,
    restore_marks,
    without_marks,
)
from genericmud.protocol.msp import SoundCue, _parse_cue
from genericmud.render.ansi import strip_ansi
from genericmud.safepath import is_allowed_host, is_unsafe

# IMAGE_MARK is where an inline image sits in the text, and a link's words sit between two
# markers of its own when the engine asks for them: see genericmud.protocol.marks. The parser
# cannot report a character offset (the ANSI, MSP and redaction passes that follow all rewrite
# the text), so it leaves the markers behind and the engine turns them into offsets once the line
# is finished. They are never spoken, logged or shown.

# The line-mode escape. Servers send it as decimal text, and it can appear more than
# once on a line (lock a mode, then mark this line).
_LINE_MODE_RE = re.compile(r"\x1b\[(?P<mode>\d{1,2})z")

# A tag: <NAME ...>, </NAME>, <!ELEMENT ...>. Attributes may be quoted and may contain
# ">" inside quotes, which is why this is not a plain [^>]* match. Both parts are possessive
# (*+): the name and the attributes can both take letters, so an unfinished "<aaaa..." would
# otherwise be retried at every split between them, quadratic in a line a player can write.
_TAG_RE = re.compile(
    r"<(?P<closing>/?)"
    r"(?P<name>[A-Za-z!][A-Za-z0-9!]*+)"
    r"(?P<attrs>(?:[^<>\"']|\"[^\"]*\"|'[^']*')*+)"
    r">"
)
# A numeric entity has at most seven digits (U+10FFFF is 1114111): anything longer is not a
# character, and int() on thousands of digits raises out of the whole line.
_ENTITY_RE = re.compile(r"&(?P<name>[A-Za-z][A-Za-z0-9]{0,31}|#\d{1,7});")

# Open tags are the only ones allowed on an open line (spec: "Only the tags described in
# this section are OPEN tags" -- text formatting and line spacing).
_OPEN_TAGS = frozenset(
    {
        "b", "bold", "strong", "i", "italic", "em", "u", "underline", "s", "strikeout",
        "c", "color", "h", "high", "font", "nobr", "p", "br", "sbr",
    }
)

# Every tag this client knows by name. A construct that is NOT in here is only treated as
# markup on a secure line, where the MUD has promised the line is tagged; on an open line it
# is left as text, because that is where a player's own words come from ("say I <build>
# things") and deleting them would be worse than showing a stray tag.
_KNOWN_TAGS = _OPEN_TAGS | frozenset(
    {
        "send", "a", "expire", "version", "support", "sound", "music", "gauge", "stat",
        "frame", "frameset", "dest", "destination", "user", "password", "image", "img",
        "filter",
        "relocate", "script", "tag", "var", "welcome", "h1", "h2", "h3", "h4", "h5", "h6",
        "hr", "small", "tt",
    }
)
# What a ``4z`` partway through a line may not promote, split the way the maintainer asked for
# (issue #110): these three do something to the player rather than show them something. USER and
# PASSWORD make the client type a login, VAR (and, for the same reason, an <!ENTITY> definition)
# sets the variables the MUD's own links expand into their commands, and IMAGE is the "large
# graphics" the spec says a player must never be able to force onto another player's client.
# Everything else is fine partway through: a link takes a keypress to follow and says what it
# sends, a sound is a sound, and VERSION and SUPPORT are the handshake.
_LIMITED_BLOCKED = frozenset({"user", "password", "var", "image", "img"})

# The named entities MXP inherits from HTML, which is the whole HTML 4 set: a MUD that writes a
# name as "C&icirc;wen" means the letter, and a screen reader would spell the entity out. Anything
# the table does not hold is left alone unless the MUD defined it, because inventing a value
# would be worse than showing it.
_ENTITIES = HTML_ENTITIES

# How many commands a <SEND> menu may offer. A MUD could otherwise hand a player a list
# nobody could read out, and each entry is another line in a dialog.
_MAX_MENU_ITEMS = 20
# MUD-defined variables (<!ENTITY>, <VAR>): how many are kept, and how much of a value. A
# server re-defining an entity on every prompt must not grow this without bound, and a value
# is text on a line, not a document.
_MAX_ENTITIES = 256
_MAX_ENTITY_VALUE = 512
# The words that follow an <!ENTITY> definition and describe it rather than giving its value.
_ENTITY_FLAGS = frozenset({"PRIVATE", "PUBLISH", "DELETE", "ADD", "REMOVE"})
# What a stored value may never carry into the output: control characters (which is where an
# ANSI or line-mode escape would come from) and the markers the engine uses to place a picture
# or a link. A value is text, so it may not become any of them.
_ENTITY_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f" + IMAGE_MARK + "\U00100000-\U0010fffd]")
# An entity name has to be one &name; can actually refer to, or it could never be expanded.
_ENTITY_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,31}")
# Inside a <SEND>, &text; stands for the link's own words: <send "examine &text;">sword</send>
# examines the sword. Reserved, so a MUD's own variable can never take its place.
_TEXT_PLACEHOLDER = re.compile(r"&text;", re.IGNORECASE)

CLIENT_NAME = "genericMud"
MXP_VERSION = "1.0"

MODE_OPEN = "open"
MODE_SECURE = "secure"
MODE_LOCKED = "locked"


@dataclass
class MxpOutcome:
    """What one fed line produced."""

    text: str
    cues: list[SoundCue] = field(default_factory=list)
    # Secure-line payloads to send back to the MUD, without the escape or the newline;
    # the caller wraps them (see :meth:`MxpParser.secure_line`).
    replies: list[str] = field(default_factory=list)
    # One :class:`Link` for each link seen, for a window that can reach them.
    links: list[Link] = field(default_factory=list)
    # (file name, base URL) for each inline image, in the order they appeared, with an
    # IMAGE_MARK left in the text where each one goes. Resolving a file name to a real
    # address needs the world's own setting, so that is the caller's job, not the
    # parser's.
    images: list[tuple[str, str]] = field(default_factory=list)
    # <USER>/<PASSWORD>: the MUD asked for the login over MXP. Only ever set on a secure
    # line, because an open line is where players' own words arrive.
    login: list[str] = field(default_factory=list)
    # <NOBR>: the caller must join the next line onto this one instead of breaking.
    no_break: bool = False
    # The same instruction, plus an open <P>: either way the next line belongs on this one.
    join_next: bool = False


class MxpParser:
    """Turns tagged MXP lines into plain text plus the few things worth acting on."""

    def __init__(self, *, client_version: str = "", mark_links: bool = False) -> None:
        # Leave markers round each link's words, so the engine can place it exactly (see
        # genericmud.protocol.marks). Off for a parser whose text is read as it stands.
        self._mark_links = mark_links
        # The number the next link's markers get. It carries on from line to line, because a
        # paragraph joins several lines' links into one line, and wraps; the engine places no
        # link whose number turns up on another link of the same line.
        self._next_mark = 0
        self._default_mode = MODE_OPEN  # what a line is read as when it says nothing
        self._mode = MODE_OPEN  # this line's mode, set by an escape on it
        self._temp_secure = False  # mode 4: the next tag only
        # The same mark, arrived at partway through a line rather than at its head, so it may not
        # promote the tags in _LIMITED_BLOCKED (see the module docstring).
        self._temp_secure_limited = False
        # An open <SEND>/<A>, and an open <VAR>. A 4z splits a line into pieces read one at a
        # time, and the closing tag can arrive in a later piece than the opening one, so each
        # keeps where its text starts in the piece being read (an index into that piece's
        # fragments), the text it covered in earlier pieces of the line, and the link or the
        # variable's name. See _carry.
        # A link also notes whether it sends its own words: a <SEND> that names no command at
        # all does, as the spec has it. One whose HREF is empty sends nothing and is no link, and
        # an <A> with no HREF (an anchor, or decoration) never was one.
        self._pending_link: tuple[int, list[str], Link, bool] | None = None
        self._pending_var: tuple[int, list[str], str] | None = None
        self._paragraph = False  # between <P> and </P> newlines are not breaks
        # A <P> opened on an open line, where players can write, ends with that line as every
        # open tag does at the newline. Otherwise "<p>" in one chat line would hold everyone's
        # output until the server happened to send "</p>".
        self._paragraph_ends_with_line = False
        self._nobr = False  # <NOBR> swallows the next newline
        self._client_version = client_version
        # Variables this MUD defined for the session, in the order they were first set; the
        # oldest is dropped once the cap is reached, so a busy prompt cannot lock the rest out.
        # They belong to one connection, and the engine makes a new parser on every connect.
        self._entities: dict[str, str] = {}

    # --- modes ---------------------------------------------------------------

    def _apply_modes(self, line: str) -> str:
        """Consume the line-mode escapes at the head of ``line`` and set the mode."""
        self._mode = self._default_mode
        self._clear_mark()
        while True:
            match = _LINE_MODE_RE.match(line)
            if match is None:
                return line
            line = line[match.end():]
            self._apply_mode(int(match.group("mode")))

    @contextmanager
    def aside(self) -> Iterator[None]:
        """Read lines that are not the MUD's, like a pack's Simulate, without disturbing the
        line the MUD is partway through: its mode and any mark it left are as they were."""
        saved = (self._mode, self._temp_secure, self._temp_secure_limited)
        try:
            yield
        finally:
            self._mode, self._temp_secure, self._temp_secure_limited = saved

    def _clear_mark(self) -> None:
        self._temp_secure = False
        self._temp_secure_limited = False

    def _mark_next_tag(self, *, limited: bool) -> None:
        """Note that the next tag is secure, and whether the mark came from partway through."""
        self._temp_secure = True
        self._temp_secure_limited = limited

    def _apply_mode(self, code: int) -> None:
        """Act on one line-mode escape."""
        if code == 0:
            self._mode = MODE_OPEN
        elif code == 1:
            self._mode = MODE_SECURE
        elif code == 2:
            self._mode = MODE_LOCKED
        elif code == 3:  # reset: everything closed, back to open
            self._mode = MODE_OPEN
            self._default_mode = MODE_OPEN
            self._paragraph = False
            self._nobr = False
        elif code == 4:
            # At the head of a line, the mark is the full one: the next tag this client knows is
            # trusted as if the line were secure, USER and IMAGE included (see the module
            # docstring on where a 4z may stand).
            self._mark_next_tag(limited=False)
        elif code in (5, 6, 7):
            self._default_mode = {5: MODE_OPEN, 6: MODE_SECURE, 7: MODE_LOCKED}[code]
            self._mode = self._default_mode
        # 10-99 are automapper/user-defined line tags: nothing to do here, but they
        # must not reach the text either, which the callers already ensure.

    # --- one line ------------------------------------------------------------

    def feed(self, line: str, *, continues: bool = False) -> MxpOutcome:
        """Parse one line from the MUD. ``line`` has no newline; the caller joins.

        ``continues`` says this is the rest of a line the caller already passed in part, because
        the MUD paused partway through it (the client shows a prompt that never got its newline
        after a moment's quiet). Nothing in it is at the head of a line: its escapes are read
        as they are partway through one, and the line keeps the mode it had.
        """
        # The markers are this client's own, so one arriving in the text is somebody's attempt
        # to move where a real picture is drawn or where a link sits.
        line = without_marks(line)
        if not continues:
            line = self._apply_modes(line)
        cues: list[SoundCue] = []
        replies: list[str] = []
        links: list[Link] = []
        images: list[tuple[str, str]] = []
        login: list[str] = []
        # A server can mark its own text secure and then drop to open (or locked) partway
        # through a line, before a player's words. So the line is read in pieces, each in the
        # mode in force where it starts. Partway through, a line may only become less trusted:
        # escapes that would make what follows secure are ignored there, since a player who
        # got an escape into their own words could otherwise make them secure. A 4z partway
        # through marks one tag and no more, which is how a server that marks every tag of
        # every line says so (issue #110).
        # An unclosed tag is forgotten at the newline.
        self._pending_link = None
        self._pending_var = None
        shown: list[str] = []
        position = 0
        for match in _LINE_MODE_RE.finditer(line):
            piece = line[position:match.start()]
            shown.append(self._parse_piece(piece, cues, replies, links, images, login))
            code = int(match.group("mode"))
            if code in (0, 2, 3):
                # A change in how the rest of the line is read ends what the piece before it
                # left waiting: a mark no tag used, and a link or variable with no closing tag
                # yet. None of them may carry trust, or words, over into text read another
                # way, and a reset closes everything anyway.
                self._clear_mark()
                self._pending_link = None
                self._pending_var = None
                self._apply_mode(code)
            elif code == 4:
                self._mark_next_tag(limited=True)
            position = match.end()
        shown.append(self._parse_piece(line[position:], cues, replies, links, images, login))
        self._pending_link = None
        self._pending_var = None
        return self._finish("".join(shown), cues, replies, links, images, login)

    def _parse_piece(
        self,
        text: str,
        cues: list[SoundCue],
        replies: list[str],
        links: list[Link],
        images: list[tuple[str, str]],
        login: list[str],
    ) -> str:
        """Read one stretch of a line in the current mode, and return the words it shows."""
        locked = self._mode == MODE_LOCKED
        # Tags first, entities second. &lt; exists precisely to write a literal "<", so
        # expanding entities before parsing tags would turn it into one and eat it.
        raw = self._parse_tags(text, cues, replies, links, images, login, locked=locked)
        # A locked line shows its text exactly as typed, entities included: "&lt;" there is the
        # five characters the MUD wanted read, not a "<".
        return self._shown(raw, locked)

    def _shown(self, raw: str, locked: bool) -> str:
        """Text after its tags are gone, as the player gets it: entities expanded, or as typed
        on a locked line.

        A marker left where a tag was is lifted out first and put back after, so an entity a
        tag happened to split ("&am<send>p;") is read exactly as it is without markers.
        """
        if locked:
            return raw
        if not has_marks(raw):
            return self._expand_entities(raw)
        bare, marks = lift_marks(raw)
        expanded, edits = self._expand_entities_with_edits(bare)
        moved = remap_through_edits([at for at, _char in marks], edits)
        return restore_marks(
            expanded, [(at, char) for at, (_old, char) in zip(moved, marks, strict=True)]
        )

    def _finish(
        self,
        text: str,
        cues: list[SoundCue],
        replies: list[str],
        links: list[Link],
        images: list[tuple[str, str]],
        login: list[str],
    ) -> MxpOutcome:
        """Apply the one spacing rule that outlives a line.

        The paragraph state does *not* reset per line -- that is the whole point of
        ``<P>``, which joins the newlines of several lines into one -- so it is cleared
        only by ``</P>`` or a reset.
        """
        no_break = self._nobr
        self._nobr = False
        if self._paragraph and self._paragraph_ends_with_line:
            self._paragraph = False
        self._paragraph_ends_with_line = False
        return MxpOutcome(
            text=text,
            cues=cues,
            replies=replies,
            links=links,
            images=images,
            login=login,
            no_break=no_break,
            # <NOBR> is one line's instruction; an open <P> lasts until </P>.
            join_next=no_break or self._paragraph,
        )

    # --- the pieces ----------------------------------------------------------

    def _entity_value(self, match: re.Match[str]) -> str:
        """What one ``&name;`` stands for, or the text as written when it stands for nothing."""
        name = match.group("name")
        if name.startswith("#"):
            code = int(name[1:])
            return chr(code) if _printable_code_point(code) else ""
        # The HTML names first and always: a MUD redefining &lt; could otherwise write a
        # "<" into text that was already read for tags, which is how escaped markup is
        # meant to stay escaped. HTML's own names are case sensitive -- &Aacute; is a capital
        # A-acute and &aacute; a small one -- so the name as written is tried first, and only
        # then in lower case, which is how the legacy all-caps forms (&AMP;, &LT;) still read.
        known = _ENTITIES.get(name)
        if known is None:
            known = _ENTITIES.get(name.lower())
        if known is not None:
            return known
        # MUD-defined names are case sensitive, as the spec says, and an unknown one stays
        # as it was written rather than becoming nothing.
        return self._entities.get(name, match.group(0))

    def _expand_entities(self, text: str) -> str:
        return _ENTITY_RE.sub(self._entity_value, text)

    def _expand_entities_with_edits(self, text: str) -> tuple[str, list[tuple[int, int, int]]]:
        """The same expansion, with (start, end, new length) for every entity that changed.

        An entity left as written is not an edit, so a position inside it stays where it is.
        """
        pieces: list[str] = []
        edits: list[tuple[int, int, int]] = []
        position = 0
        for match in _ENTITY_RE.finditer(text):
            value = self._entity_value(match)
            pieces.append(text[position:match.start()])
            pieces.append(value)
            if value != match.group(0):
                edits.append((match.start(), match.end(), len(value)))
            position = match.end()
        pieces.append(text[position:])
        return "".join(pieces), edits

    # --- MUD-defined variables ------------------------------------------------

    def _set_entity(self, name: str, value: str) -> None:
        """Store one variable's value, within the caps that keep a session from growing."""
        if _ENTITY_NAME.fullmatch(name) is None:
            return  # could never be referred to as &name;
        if name.lower() == "text":
            return  # &text; is a link's own words, not a variable
        if name not in self._entities and len(self._entities) >= _MAX_ENTITIES:
            del self._entities[next(iter(self._entities))]  # the oldest gives way
        self._entities[name] = _ENTITY_UNSAFE.sub("", value)[:_MAX_ENTITY_VALUE]

    def _define_entity(self, attrs: str) -> None:
        """Act on ``<!ENTITY Name Value [DESC=...] [PRIVATE] [PUBLISH] [DELETE] [ADD] [REMOVE]>``.

        The value is text, never markup: it is expanded after the line has been read for tags,
        so a definition cannot smuggle a tag of its own past the security rule that decides
        which tags run on which kind of line.
        """
        tokens = _tokens(attrs.strip())
        if not tokens:
            return
        name = _unquote(tokens[0])
        flags: set[str] = set()
        value = ""
        for token in tokens[1:]:
            upper = token.upper()
            if upper in _ENTITY_FLAGS:
                flags.add(upper)
            elif "=" in token and token[0] not in "\"'":
                continue  # DESC= and the like describe the variable; nothing here uses them
            elif not value:
                value = _unquote(token)
        if "DELETE" in flags:
            self._entities.pop(name, None)
            return
        if "ADD" in flags or "REMOVE" in flags:
            items = [item for item in self._entities.get(name, "").split("|") if item]
            if "ADD" in flags:
                items.append(value)
            else:
                items = [item for item in items if item != value]
            self._set_entity(name, "|".join(items))
            return
        self._set_entity(name, value)

    def _parse_tags(
        self,
        text: str,
        cues: list[SoundCue],
        replies: list[str],
        links: list[Link],
        images: list[tuple[str, str]],
        login: list[str],
        *,
        locked: bool = False,
    ) -> str:
        """Remove every tag, acting on the few that mean something here.

        ``locked`` reads the stretch the way a locked line is read: nothing is markup except the
        one tag a ``4z`` marked, and everything else is the text it looks like. That is how a
        server still completes the <VERSION> handshake while its lines are locked.
        """
        out: list[str] = []
        position = 0
        for match in _TAG_RE.finditer(text):
            name = match.group("name").lower()
            closing = bool(match.group("closing"))
            marked = self._temp_secure
            limited = self._temp_secure_limited
            self._clear_mark()  # one 4z promotes one tag, whatever that tag turns out to be
            secure_ok = self._mode == MODE_SECURE or marked
            # A mark partway through a line vouches for one tag, not for the line: it can't
            # promote what only a secure line may ask for (see the module docstring), and a <P>
            # it opens ends with the line. A line that is secure already needs no vouching.
            vouched = self._mode == MODE_SECURE or (marked and not limited)
            promotes = secure_ok and (
                vouched or not (name in _LIMITED_BLOCKED or name.startswith("!"))
            )
            if locked and not secure_ok:
                # On a locked line only the marked tag is markup; "<b>" and "&lt;" are words.
                continue
            if (
                self._mode != MODE_SECURE
                and name not in _KNOWN_TAGS
                and name != "!"
            ):
                # Not markup this client knows, on a line where the MUD only promised open
                # tags. That is most likely a player's own words ("say I <build> things"),
                # so it stays as text rather than being quietly deleted.
                continue
            out.append(text[position:match.start()])
            position = match.end()
            if name.startswith("!"):
                # <!ELEMENT>, <!ATTLIST>, <!TAG>: definitions, never output. Of those, only the
                # variables are used here, and only on a line the MUD owns -- a definition is a
                # secure command, so one arriving on an open line is left as the text it is.
                if promotes and name in ("!entity", "!en"):
                    self._define_entity(match.group("attrs"))
                continue
            if (name in _OPEN_TAGS and not locked) or promotes:
                self._act(
                    name, match.group("attrs"), closing, cues, replies, out, links, images,
                    login, secure=vouched,
                )
            # A secure tag on an open line is dropped without action, exactly as the
            # security rule requires; its text stays, which is the safe half.
            if name == "var" and promotes:
                # The text of a <VAR> is both the variable's value and what the player sees. Its
                # closing tag can arrive in a later piece, as a link's can.
                if closing:
                    if self._pending_var is not None:
                        start, carried, var_name = self._pending_var
                        self._pending_var = None
                        self._set_entity(var_name, "".join([*carried, *out[start:]]))
                else:
                    self._pending_var = (len(out), [], _first_token(match.group("attrs")))
            if name in ("send", "a") and not closing and promotes:
                # Where its words start is an index into this piece's fragments, so noting it
                # costs nothing however long the line is. A 4z splits a line into pieces, and
                # the reporter's server marks both halves of a link, so the closing tag usually
                # arrives in a later piece (see _carry).
                attrs = match.group("attrs")
                link = _link(attrs, self._expand_entities)
                if self._mark_links:
                    # Its marker goes where its words start. A link that is never closed leaves
                    # this one alone in the line, and the engine places nothing for it.
                    number = self._next_mark
                    self._next_mark = (number + 1) % LINK_MARK_COUNT
                    out.append(link_mark(number))
                    link = replace(link, mark=number)
                uses_words = name == "send" and not _names_a_command(attrs)
                self._pending_link = (len(out), [], link, uses_words)
            elif name in ("send", "a") and closing and self._pending_link is not None:
                start, carried, link, uses_words = self._pending_link
                self._pending_link = None
                # Its words are what the player was shown, piece by piece, or a link whose
                # words use an entity (&amp;, or a MUD's own &target;) could never be found in
                # the line it sits in. An image inside a link leaves a marker where it sits, and
                # a colour code inside one is shown as colour: neither is words, so neither may
                # become the link's name or go to the MUD in its command.
                words = _link_words(
                    "".join([*carried, self._shown("".join(out[start:]), locked)])
                )
                finished = _with_words(link, words)
                if uses_words and words:
                    # A <SEND> that names no command sends its own words: <send>north</send>
                    # goes north, as the spec has it. One whose HREF is empty names nothing to
                    # send and stays no link at all.
                    finished = replace(finished, command=words)
                if finished.command:
                    links.append(finished)
                    if finished.mark >= 0:
                        out.append(link_mark(finished.mark))  # where its words end
        out.append(text[position:])
        self._carry(out, locked)
        return "".join(out)

    def _carry(self, out: list[str], locked: bool) -> None:
        """Carry an open link or variable on into the next piece of the line.

        What it covered in this piece is kept as it stands now: a link's words as this piece is
        shown, so an entity the MUD redefines later in the line can't change words the player
        has already been given, and a variable's text before entities, which is its value. In
        the next piece its text starts at the first fragment. Each piece is joined once, so a
        line full of links costs what they say and no more.
        """
        if self._pending_link is not None:
            start, carried, link, uses_words = self._pending_link
            carried.append(self._shown("".join(out[start:]), locked))
            self._pending_link = (0, carried, link, uses_words)
        if self._pending_var is not None:
            start, carried, var_name = self._pending_var
            carried.append("".join(out[start:]))
            self._pending_var = (0, carried, var_name)

    def _act(
        self,
        name: str,
        attrs: str,
        closing: bool,
        cues: list[SoundCue],
        replies: list[str],
        out: list[str],
        links: list[Link],
        images: list[tuple[str, str]],
        login: list[str],
        *,
        secure: bool = False,
    ) -> None:
        """Do the handful of things this client acts on."""
        if name in ("br", "sbr"):
            out.append("\n")
        elif name == "p":
            self._paragraph = not closing
            self._paragraph_ends_with_line = not closing and not secure
        elif name == "nobr":
            self._nobr = True
        elif name in ("sound", "music") and not closing:
            cue = _sound_cue(name, attrs)
            if cue is not None:
                cues.append(cue)
        elif name in ("image", "img") and not closing:
            # Reachable only on a secure line: an image is exactly the "large graphics" the
            # spec says a player must not be able to force onto another player's client.
            image = _image_attrs(attrs)
            if image is not None:
                images.append(image)
                out.append(IMAGE_MARK)  # where it sits; the engine turns this into an offset
        elif name == "version" and not closing:
            replies.append(self._version_reply(attrs))
        elif name == "support" and not closing:
            replies.append(_support_reply(attrs))
        elif name in ("user", "password") and not closing:
            # The MUD is asking for the login. Only reachable on a secure line, because
            # every branch of _parse_tags runs _act for a secure tag or an open one, and
            # these are not open tags.
            login.append(name)

    def _version_reply(self, attrs: str) -> str:
        # The MUD may send <VERSION styleversion>; the client echoes the style back.
        style = attrs.strip().split()[0] if attrs.strip() else ""
        parts = [f"MXP={MXP_VERSION}"]
        if style:
            parts.append(f"STYLE={style}")
        parts.append(f"CLIENT={CLIENT_NAME}")
        if self._client_version:
            parts.append(f"VERSION={self._client_version}")
        return "<VERSION " + " ".join(parts) + ">"

    # --- what the caller sends back ------------------------------------------

    @staticmethod
    def secure_line(payload: str) -> str:
        """Wrap a reply so the MUD can tell it came from the client, not the player."""
        return "\x1b[1z" + payload + "\n"


def _printable_code_point(code: int) -> bool:
    """Whether a numeric entity may become text: not a control character (C0, DEL or the C1
    range, which includes a one-byte ANSI escape), not half of a surrogate pair (which can't
    be written to a log), and not one of this client's own markers."""
    if code < 32 or 0x7F <= code <= 0x9F:
        return False
    if 0xD800 <= code <= 0xDFFF:
        return False
    if code >= 0x110000:
        return False
    return chr(code) != IMAGE_MARK and not is_link_mark(chr(code))


def _support_reply(attrs: str) -> str:
    """Answer <SUPPORT>: what this client handles, and a "-" for what it doesn't.

    Only the tags this client does something with are advertised. Claiming support for
    the rest would invite servers to send what is then thrown away.
    """
    # "send"/"a" are here because the client can now follow a link, not because it ignores
    # one: advertising a tag it did nothing with would invite servers to send it for nothing.
    supported = {
        "br", "sbr", "p", "nobr", "sound", "music", "version", "support", "send", "a",
        "image",
    }
    asked = attrs.replace("*", "").lower().split()
    if not asked:
        return "<SUPPORTS " + " ".join(f"+{name.upper()}" for name in sorted(supported)) + ">"
    answers = []
    for request in asked:
        base = request.split(".")[0]
        answers.append(("+" if base in supported else "-") + request.upper())
    return "<SUPPORTS " + " ".join(answers) + ">"


def _link_words(shown: str) -> str:
    """A link's words as the player hears them: no image marker, no colour codes, and none of
    the spaces round them."""
    return strip_ansi(shown.replace(IMAGE_MARK, "")).strip()


def _with_words(link: Link, words: str) -> Link:
    """The finished link: its words, with &text; in what it does replaced by them."""

    def fill(value: str) -> str:
        return _TEXT_PLACEHOLDER.sub(lambda _match: words, value)

    return replace(
        link,
        text=words,
        command=fill(link.command),
        hint=fill(link.hint),
        choices=tuple((fill(command), fill(caption)) for command, caption in link.choices),
    )


def _link(attrs: str, expand: Callable[[str], str] = lambda value: value) -> Link:
    """What a ``<SEND>``/``<A>`` tag asks for, before its words are known.

    The command is ``HREF=`` or the first bare argument. A bare ``PROMPT`` argument, which the
    spec puts after the command, asks for the text to land in the player's own command line
    instead of going to the MUD -- so a link can offer to start a command without finishing
    it, and the player completes or abandons it.

    A command with ``|`` in it is a menu of several, and ``HINT=`` captions them (see
    :func:`_menu_captions`). A menu lets a MUD offer a choice without spending a line on every
    option, and following one asks which rather than assuming the first.
    """
    tokens = _tokens(attrs.strip())
    href = re.search(
        r"HREF\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", attrs, re.IGNORECASE
    )
    command = ""
    if href is not None:
        command = next((group for group in href.groups() if group is not None), "")
    else:
        for token in tokens:
            if "=" in token and token[0] not in "\"'":
                continue  # EXPIRE= and any other named argument comes before or after
            if token.lower() == "prompt":
                # The PROMPT keyword, unquoted, is the flag and never the command: <send
                # prompt>tell Bob </send> types its own words. A link that sends the word
                # "prompt" quotes it, or names it HREF.
                continue
            command = _unquote(token)
            break
    # The MUD's variables are filled in before a menu is split, as Mudlet does: a variable
    # can hold a whole menu ("buy &text;|sell &text;") for a shop to reuse on every item.
    command = expand(command)
    captions = expand(_attribute(attrs, "HINT")).split("|")
    entries = command.split("|")
    parts = [entry for entry in entries if entry.strip()]
    choices: tuple[tuple[str, str], ...] = ()
    own_caption = captions[0]
    if len(parts) > 1:
        own_caption, entry_captions = _menu_captions(captions, len(entries))
        # Captions pair with entries by the position the MUD wrote them in, so an empty entry
        # (a separator in a mouse menu) takes its caption with it instead of shifting every
        # later one onto the wrong command. Entries are trimmed: the separators are what
        # matter, not the spacing round them. A command with no caption is offered as itself.
        pairs = [
            (entry.strip(), entry_captions[index] if index < len(entry_captions) else "")
            for index, entry in enumerate(entries)
            if entry.strip()
        ]
        choices = tuple(pairs[:_MAX_MENU_ITEMS])
        single = choices[0][0]
    else:
        # One command, kept exactly as the MUD wrote it: PROMPT's trailing space is the whole
        # point of that tag, and trimming here would glue the player's next word onto it.
        single = command if parts else ""
    return Link(
        "",
        single,
        # A menu is not a typed command: PROMPT belongs to the one command it describes.
        False if choices else _has_prompt_flag(attrs),
        own_caption,
        choices,
    )


def _menu_captions(captions: list[str], entries: int) -> tuple[str, list[str]]:
    """Split a menu's ``HINT=`` into the link's own caption and one caption per entry.

    Read the way Mudlet reads it (TTextEdit's hint offset): one more caption than entries
    means the first is the link's own and the rest go with the entries in order; otherwise
    they pair with the entries one to one and the link has none of its own. A single caption
    over a menu is the link's own, and its commands are offered as themselves.
    """
    if len(captions) > entries:
        return captions[0], captions[1:]
    if len(captions) == 1:
        return captions[0], []
    return "", captions


def _attribute(attrs: str, name: str) -> str:
    """One named argument's value, quoted or bare, or "" when the tag hasn't got it."""
    found = re.search(
        name + r"\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", attrs, re.IGNORECASE
    )
    if found is None:
        return ""
    return next((group for group in found.groups() if group is not None), "")


# A named argument with its value, quoted or bare: HINT="Buy it", EXPIRE=shop.
_NAMED_ARGUMENT = re.compile(r"""[A-Za-z_][\w-]*\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""")


def _names_a_command(attrs: str) -> bool:
    """Whether a ``<SEND>``/``<A>`` tag names a command at all: an HREF, even an empty one, or
    a bare argument that isn't the PROMPT keyword (see :func:`_link`)."""
    if re.search(r"HREF\s*=", attrs, re.IGNORECASE) is not None:
        return True
    for token in _tokens(attrs.strip()):
        if "=" in token and token[0] not in "\"'":
            continue
        if token.lower() == "prompt":
            continue
        return True
    return False


def _has_prompt_flag(attrs: str) -> bool:
    """Whether a ``<SEND>`` asks for its command to be typed rather than sent.

    Only a bare keyword counts: not a quoted argument (the command itself is usually quoted,
    and a command that happens to read "tell prompt " is a command), and not the value of a
    named one (``hint=prompt`` is a caption). A link that sends the word "prompt" writes it
    quoted or as its HREF, so the unquoted keyword is always the flag (see :func:`_link`).
    """
    outside = _NAMED_ARGUMENT.sub(" ", attrs)
    outside = re.sub(r"\"[^\"]*\"|'[^']*'", " ", outside)
    return re.search(r"(?<![\w-])prompt(?![\w-])", outside, re.IGNORECASE) is not None


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _first_token(attrs: str) -> str:
    """The name a tag carries bare or named: both ``<VAR Hp>`` and ``<VAR Name=Hp>``."""
    tokens = _tokens(attrs.strip())
    if not tokens:
        return ""
    token = tokens[0]
    if "=" in token and token[0] not in "\"'":
        return _unquote(token.split("=", 1)[1])
    return _unquote(token)


def _tokens(attrs: str) -> list[str]:
    """Split a tag's attributes into bare and K=V tokens, respecting quotes."""
    out: list[str] = []
    index = 0
    length = len(attrs)
    while index < length:
        char = attrs[index]
        if char.isspace():
            index += 1
            continue
        if char in "\"'":
            end = attrs.find(char, index + 1)
            end = length if end < 0 else end
            out.append(attrs[index:end + 1])
            index = end + 1
            continue
        end = index
        while end < length and not attrs[end].isspace():
            end += 1
        out.append(attrs[index:end])
        index = end
    return out


def _image_attrs(attrs: str) -> tuple[str, str] | None:
    """(file name, base URL) from an ``<IMAGE>``/``<IMG>`` tag, or None if it names no file.

    The spec's own example is ``<IMAGE fname="mypic.gif" url="http://myserver.com/images/">``,
    and arguments may be named or positional in either case, so both are accepted. Every other
    argument (size, alignment, ISMAP) is visual and is not kept: an image map's coordinates are
    something a keyboard can't produce, and the image itself is offered as a link instead.
    """
    named: dict[str, str] = {}
    positional: list[str] = []
    for token in _tokens(attrs):
        if "=" in token and token[0] not in "\"'":
            key, value = token.split("=", 1)
            named[key.upper()] = _unquote(value)
        else:
            positional.append(_unquote(token))
    name = named.get("FNAME") or (positional[0] if positional else "")
    if not name:
        return None
    base = named.get("URL") or (positional[1] if len(positional) > 1 else "")
    return (name, base)


def resolve_image_url(file: str, base: str, fallback: str, trusted: str = "") -> str:
    """The address of an inline image, or "" when this client can't say where it lives.

    The spec builds the address by appending the file name to the tag's ``URL`` argument. Most
    MUDs leave ``URL`` out and expect the client to have an images location configured -- the
    same assumption MSP's ``U=`` makes for sounds -- so the world's own setting stands in for it.

    Only ``http``/``https`` is ever returned. An ``<img src>`` or a browser launch pointed at
    anything else is not a choice a MUD gets to make, and a file name that tries to be a path
    (absolute, drive-qualified, ``..``) is refused rather than cleaned up. ``trusted`` is the
    address the MUD session is on, which is the one non-public host a picture may come from --
    a MUD running on the player's own machine can serve its own images.
    """
    name = file.strip().replace("\\", "/")
    if not name or is_unsafe(name):
        return ""
    if name.lower().startswith(("http://", "https://")):
        url = name  # an absolute address in FName: legal for MSP, and http(s) only, same rule
    else:
        root = (base or fallback).strip()
        if not root.lower().startswith(("http://", "https://")):
            return ""
        url = root.rstrip("/") + "/" + name.lstrip("/")
    return url if is_allowed_host(urlparse(url).hostname or "", trusted) else ""


def _sound_cue(kind: str, attrs: str) -> SoundCue | None:
    """<SOUND>/<MUSIC> use MSP's own attributes, so MSP's parser reads them.

    MXP allows them by position as well as named (``<SOUND "oof.wav" 50 2>``), and MSP's
    parser wants the file name bare and first, so a ``FName=`` is unwrapped before it is
    handed over.
    """
    tokens = _tokens(attrs)
    if not tokens:
        return None
    first = tokens[0]
    if "=" in first:
        key, value = first.split("=", 1)
        if key.upper() != "FNAME":
            return None
        name = _unquote(value)
    else:
        name = _unquote(first)
    if not name:
        return None
    positional = ("V", "L", "P", "T", "U")
    parts = [name]
    position = 0
    for token in tokens[1:]:
        if "=" in token:
            key, value = token.split("=", 1)
            parts.append(f"{key.upper()}={_unquote(value)}")
        elif position < len(positional):
            parts.append(f"{positional[position]}={_unquote(token)}")
            position += 1
    return _parse_cue("music" if kind == "music" else "sound", " ".join(parts))


