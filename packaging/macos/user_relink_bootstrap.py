"""User-only custom PyInstaller hook; must execute before built-in Qt hooks."""
from user_relink_entry import establish_before_qt

establish_before_qt()
