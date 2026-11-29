"""What the app may do with the files of a library (``Library.mode``): the API sends these with every library so the
interface hides or explains the actions an in-place library does not have, instead of showing an error after a click.
The write guard (services/write_guard.py) enforces the same rules on the server whatever a client sends."""

from __future__ import annotations


def capabilities(lib) -> dict:
    """Per library: ``mode`` and what changes files. In an in-place library "remove" hides the item in the app
    (``remove_hides``), notes, subtitles and found covers live in the data folder (``extras_in_data``) and no
    sidecar is written."""
    in_place = bool(getattr(lib, "in_place", False))
    managed = not in_place
    return {
        "mode": "in_place" if in_place else "managed",
        "can_add_files": managed,  # uploads, Dump accepts into it, specials, extra formats, episode uploads
        "can_move_files": managed,  # another library, tidy-up, library move, restore original name, folder moves
        "can_rewrite_files": managed,  # ComicInfo.xml, CBR -> CBZ, replace file
        "can_trash_files": managed,  # file trash (in place: hidden in the app instead)
        "remove_hides": in_place,
        "dump_target": managed and not getattr(lib, "is_dump", False),
        "sidecars": managed,
        "extras_in_data": in_place,
    }


def of_library_id(db, library_id: int | None) -> dict:
    from ..models import Library

    lib = db.get(Library, library_id) if library_id else None
    return capabilities(lib) if lib is not None else capabilities(None)
