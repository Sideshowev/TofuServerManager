"""How big a dialog opens, kept apart from tkinter so it can be tested."""


def fit_size(req_w, req_h, min_w, asked_h, scrolls, screen_w, screen_h):
    """Width and height for a dialog after its contents are laid out.

    A dialog grows to show everything it asks for. One whose main part scrolls asks for very little
    height (a scrolling area only wants a token 200px), so shrinking it to that left a tiny window to
    scroll through: such a dialog keeps the height it was opened with. Both stay on the screen.
    """
    w = max(req_w + 44, int(min_w))
    h = max(req_h + 28, 220)
    if scrolls:
        h = max(h, int(asked_h))
    return min(w, screen_w - 40), min(h, screen_h - 100)


def keep_on_screen(body, *rows):
    """Keep a window's button row (and lines like a status text) in view under its main part.

    tkinter hands out room in the order things were packed. A row packed after a tall form got what was
    left, which in a small window was nothing: Next was missing on the setup walkthrough and Save on Edit
    Server. This gives the rows their room first and lets the main part have the rest. Call it once the
    rows are packed; name them from top to bottom.
    """
    # a scrolling area is packed as the frame around it
    first = getattr(body, "_parent_frame", None) or body
    for row in reversed(rows):
        try:
            row.pack_configure(side="bottom", before=first)
        except Exception as e:          # the window still opens, laid out the old way
            print("[WARN] window layout:", e)
