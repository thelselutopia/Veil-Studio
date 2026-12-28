"""Shared file checks for the catalog and standalone Blender scripts."""
from pathlib import Path


def checked_path(path, root, *, directory=False, optional=False):
    """Reject links before canonicalization, including broken optional metadata links."""
    path = Path(path)
    if not root or not path.is_absolute() or ".." in path.parts or not path.is_relative_to(root):
        raise ValueError(f"Unapproved content path: {path}")
    try:
        for part in (*reversed(path.parents), path):
            if part.is_symlink():
                raise ValueError(f"Symlink in content path: {part}")
        if optional:
            try:
                path.lstat()
            except FileNotFoundError:
                return None
        canonical = path.resolve(strict=True)
        if canonical.is_relative_to(Path(root).resolve(strict=True)) and (
            canonical.is_dir() if directory else canonical.is_file()
        ):
            return canonical
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Unavailable content path: {path}") from exc
    raise ValueError(f"Invalid content path: {path}")


def material_files(slug, folder, root):
    folder = checked_path(folder, root, directory=True)
    if folder != Path(root) / "materials" / slug / "maps":
        raise ValueError(f"Invalid maps directory for {slug}")
    maps = {channel: checked_path(folder / f"{slug}_{channel}.png", root)
            for channel in ("albedo", "roughness", "metallic", "normal")}
    return maps, checked_path(folder / "export.json", root, optional=True)
