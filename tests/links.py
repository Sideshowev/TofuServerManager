"""A second name for a folder, made the same way on Windows and Linux (for tests)."""
import os


def link_dir(target, link):
    """Make `link` a second name for the folder `target`."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(os.path.abspath(str(target)), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)
