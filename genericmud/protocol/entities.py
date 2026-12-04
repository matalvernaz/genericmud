"""The HTML entities a MUD may write, and the characters they stand for.

Pueblo means HTML, so a world that talks Pueblo escapes what it sends: a character called
``Cîwen`` arrives as ``C&icirc;wen``. MUSHclient decodes the whole HTML set and shows the name;
genericMud knew six names, so every other one stayed as the text it was written as, and a screen
reader spells it out -- "C ampersand i-c-i-r-c semicolon wen".

The table is HTML 4's (``html.entities.name2codepoint``, 252 names): it holds every accented
letter a character name can carry, and it is a closed list rather than HTML 5's two thousand
names, most of which are symbols or newer punctuation no MUD of this age sends. A name the table
does not hold is left exactly as written, which is what keeps a soundpack's own ``&target;`` a
word rather than a silent gap.

Two entries differ from what HTML would say, on purpose:

* ``&nbsp;`` becomes an ordinary space. A no-break space is announced as a character by some
  screen readers, and inside one line of MUD text it separates nothing.
* ``&apos;`` is kept. The standard library's HTML 4 table leaves it out, though it exists in XML
  and packs and worlds do send it.
"""

from __future__ import annotations

from html.entities import name2codepoint

HTML_ENTITIES: dict[str, str] = {
    name: chr(codepoint) for name, codepoint in name2codepoint.items()
}
HTML_ENTITIES["nbsp"] = " "  # a space, not U+00A0: see above
HTML_ENTITIES["apos"] = "'"
