from rich.style import Style
from rich.text import Text

AMBER = "#ffbf73"
WORDMARK = (
    "███████╗ █████╗ ██╗   ██╗██╗  ████████╗██╗     ██╗███╗   ██╗███████╗",
    "██╔════╝██╔══██╗██║   ██║██║  ╚══██╔══╝██║     ██║████╗  ██║██╔════╝",
    "█████╗  ███████║██║   ██║██║     ██║   ██║     ██║██╔██╗ ██║█████╗",
    "██╔══╝  ██╔══██║██║   ██║██║     ██║   ██║     ██║██║╚██╗██║██╔══╝",
    "██║     ██║  ██║╚██████╔╝███████╗██║   ███████╗██║██║ ╚████║███████╗",
    "╚═╝     ╚═╝  ╚═╝ ╚═════╝ ╚══════╝╚═╝   ╚══════╝╚═╝╚═╝  ╚═══╝╚══════╝",
)

_WORDMARK_INK = ("#fff0cf", "#ffe1aa", "#ffd18f", "#ffbf73", "#f3a760", "#cf854b")
_OWL_INK = {
    "t": "#ffbf73",
    "o": "#a3663d",
    "x": "#694334",
    "i": "#ffe9c3",
    "p": "#1a2029",
    "w": "#ffffff",
    "b": "#ffe273",
}
_OWL_PIXELS = (
    "  tt             tt  ",
    "  ttt           ttt  ",
    "  ootttttttttttttoo  ",
    " oottooooooooooottoo ",
    " ootiiiiitotiiiiitoo ",
    "ootiippiitotiippiitoo",
    "ootipwpiitbtiipwpitoo",
    "ootipppiibbbiipppitoo",
    " ootiiiiitbtiiiiitoo ",
    " oootttttoootttttooo ",
    "  ooottoootooottooo  ",
    "   ooootttttttoooo   ",
    "    ooooooooooooo    ",
    "       xxoooxx       ",
)


def wordmark() -> Text:
    art = Text(no_wrap=True, overflow="crop")
    for row, ink in zip(WORDMARK, _WORDMARK_INK):
        if art:
            art.append("\n")
        art.append(row, style=ink)
    return art


def owl() -> Text:
    art = Text(no_wrap=True, overflow="crop")
    # Half blocks use the top and bottom halves of each terminal cell as pixels.
    for top, bottom in zip(_OWL_PIXELS[::2], _OWL_PIXELS[1::2]):
        if art:
            art.append("\n")
        for upper, lower in zip(top, bottom):
            ink, shadow = _OWL_INK.get(upper), _OWL_INK.get(lower)
            if ink and shadow:
                art.append("▀", Style(color=ink, bgcolor=shadow))
            elif ink:
                art.append("▀", ink)
            elif shadow:
                art.append("▄", shadow)
            else:
                art.append(" ")
    return art
