"""On-demand SD archive navigation shared by the selector and archive buttons."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo


_IMAGE_NAME = re.compile(r"^(\d{2})(\d{2})(\d{2})\d{2}\.JPG$", re.IGNORECASE)
_PAGE_SIZE = 100


def archive_timestamp(path: str | None) -> float | None:
    parts = str(path or "").strip("/").split("/")
    if len(parts) < 5 or parts[0].upper() != "WATERMTR":
        return None
    match = _IMAGE_NAME.fullmatch(parts[-1])
    if not match:
        return None
    try:
        stamp = datetime(int(parts[1]), int(parts[2]), int(parts[3]),
                         int(match.group(1)), int(match.group(2)), int(match.group(3)),
                         tzinfo=timezone.utc)
        return stamp.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def archive_local_date(path: str | None, timezone_name: str) -> date | None:
    stamp = archive_timestamp(path)
    if stamp is None:
        return None
    try:
        return datetime.fromtimestamp(stamp, ZoneInfo(timezone_name)).date()
    except (ValueError, OverflowError):
        return None


def archive_date_options(card: dict, timezone_name: str) -> list[str]:
    oldest = archive_local_date(card.get("oldest_image"), timezone_name)
    newest = archive_local_date(card.get("newest_image"), timezone_name)
    if not oldest or not newest:
        return []
    if newest < oldest:
        oldest, newest = newest, oldest
    if (newest - oldest).days > 3650:
        oldest = newest - timedelta(days=3650)
    return [(oldest + timedelta(days=index)).isoformat()
            for index in range((newest - oldest).days + 1)]


async def async_fetch_page(session, base: str, selected_date: str, offset: int,
                           newest: bool = False) -> tuple[list[dict], int, int]:
    async with session.get(
        f"{base.rstrip('/')}/api/archive",
        params={"date": selected_date, "offset": max(0, int(offset)),
                **({"edge": "newest"} if newest else {})},
        headers={"Cache-Control": "no-store"}, timeout=45,
    ) as response:
        result = await response.json()
        if response.status >= 400 or not result.get("available"):
            raise RuntimeError(result.get("error") or "SD-arkivet kunne ikke læses")
    images = []
    for item in result.get("images", []):
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        stamp = item.get("timestamp") or archive_timestamp(path)
        if (isinstance(path, str) and path.startswith("/WATERMTR/")
                and path.lower().endswith(".jpg") and stamp is not None):
            images.append({**item, "timestamp": float(stamp)})
    images.sort(key=lambda item: (item["timestamp"], item["path"]))
    actual_offset = max(0, int(result.get("offset", offset) or 0))
    return images, max(0, int(result.get("match_count") or 0)), actual_offset


async def async_fetch_reading(session, base: str, path: str) -> dict | None:
    """Fetch OCR metadata for one selected SD path; never use the live meter value."""
    if not isinstance(path, str) or not path.startswith("/WATERMTR/") or ".." in path:
        return None
    try:
        async with session.get(
            f"{base.rstrip('/')}/api/archive-reading", params={"path": path},
            headers={"Cache-Control": "no-store"}, timeout=8,
        ) as response:
            if response.status >= 400:
                return None
            result = await response.json(content_type=None)
        reading = result.get("reading") if isinstance(result, dict) and "reading" in result else result
        if not isinstance(reading, dict) or reading.get("path") != path:
            return None
        return reading
    except Exception:
        # OCR metadata is optional and must never prevent navigation of SD JPEGs.
        return None


def _update_navigation(state: dict, card: dict, timezone_name: str) -> None:
    options = archive_date_options(card, timezone_name)
    current_date = state.get("date")
    date_index = options.index(current_date) if current_date in options else -1
    images = state.get("images") or []
    index = int(state.get("index", -1))
    offset = int(state.get("offset", 0))
    count = int(state.get("date_count", 0))
    selected_path = images[index].get("path") if 0 <= index < len(images) else None
    state["can_previous"] = bool(images and index > 0) or offset > 0 or date_index > 0
    state["can_next"] = (bool(images and index < len(images) - 1)
                          or offset + len(images) < count
                          or date_index >= 0 and date_index < len(options) - 1
                          or bool(selected_path and card.get("newest_image")
                                  and selected_path < card.get("newest_image")))
    state["total_count"] = int(card.get("image_count") or 0)


def publish_archive(coordinator, **updates) -> None:
    state = coordinator.archive_state
    state.update(updates)
    card = (coordinator.data or {}).get("sd_card") or {}
    timezone_name = getattr(getattr(coordinator, "hass", None), "config", None)
    timezone_name = getattr(timezone_name, "time_zone", "Europe/Copenhagen")
    _update_navigation(state, card, timezone_name)
    coordinator.async_set_updated_data(dict(coordinator.data or {}))


async def async_load_date(coordinator, session, base: str, selected_date: str,
                          offset: int = 0, newest: bool = True,
                          latest_page: bool = True) -> bool:
    """Load one local day and select its oldest or newest image."""
    timezone_name = coordinator.hass.config.time_zone
    card = (coordinator.data or {}).get("sd_card") or {}
    if selected_date not in archive_date_options(card, timezone_name):
        raise RuntimeError("Datoen findes ikke i SD-arkivet")
    images, count, offset = await async_fetch_page(
        session, base, selected_date, offset, newest=bool(latest_page and newest))
    index = len(images) - 1 if newest and images else 0 if images else -1
    reading = await async_fetch_reading(session, base, images[index]["path"]) if index >= 0 else None
    publish_archive(coordinator, date=selected_date, images=images, index=index,
                    offset=offset, date_count=count, reading=reading, error=None if images else "Ingen billeder på den valgte dato")
    return bool(images)


async def async_select_edge(coordinator, session, base: str, edge: str) -> bool:
    card = (coordinator.data or {}).get("sd_card") or {}
    options = archive_date_options(card, coordinator.hass.config.time_zone)
    ordered = options if edge == "oldest" else list(reversed(options))
    for selected_date in ordered:
        try:
            if await async_load_date(coordinator, session, base, selected_date,
                                     newest=edge != "oldest"):
                return True
        except Exception as exc:
            publish_archive(coordinator, error=str(exc))
            return False
    publish_archive(coordinator, date=ordered[0] if ordered else None,
                    images=[], index=-1, offset=0, date_count=0,
                    error="SD-arkivet indeholder ingen læsbare billeder")
    return False


async def async_move(coordinator, session, base: str, step: int) -> bool:
    state = coordinator.archive_state
    card = (coordinator.data or {}).get("sd_card") or {}
    options = archive_date_options(card, coordinator.hass.config.time_zone)
    images = state.get("images") or []
    index = int(state.get("index", -1))
    offset = int(state.get("offset", 0))
    selected_date = state.get("date")
    if not selected_date or selected_date not in options:
        return await async_select_edge(coordinator, session, base,
                                       "newest" if step > 0 else "oldest")
    if not images:
        if state.get("error") and not str(state.get("error")).startswith("Ingen billeder"):
            return False
        date_index = options.index(selected_date)
        candidates = options[date_index + 1:] if step > 0 else list(reversed(options[:date_index]))
        for candidate in candidates:
            try:
                if await async_load_date(coordinator, session, base, candidate,
                                         newest=step < 0):
                    return True
            except Exception as exc:
                publish_archive(coordinator, error=str(exc))
                return False
        return False

    # Refresh the page only on explicit forward navigation at its visible end.
    # New automatic captures therefore never interrupt an older-image review.
    if step > 0 and index == len(images) - 1 and offset + len(images) >= int(state.get("date_count", 0)):
        try:
            refreshed, refreshed_count, _ = await async_fetch_page(session, base, selected_date, offset)
            current_path = images[index].get("path") if 0 <= index < len(images) else None
            state.update(images=refreshed, date_count=refreshed_count)
            if current_path:
                index = next((i for i, item in enumerate(refreshed) if item.get("path") == current_path), len(refreshed) - 1)
        except Exception as exc:
            publish_archive(coordinator, error=f"Arkivet kunne ikke opdateres: {exc}")
            return False

    target = index + step
    if 0 <= target < len(state.get("images") or []):
        selected = state["images"][target]
        reading = await async_fetch_reading(session, base, selected["path"])
        publish_archive(coordinator, index=target, reading=reading, error=None)
        return True

    count = int(state.get("date_count", 0))
    if step > 0 and offset + len(state.get("images") or []) < count:
        return await async_load_date(coordinator, session, base, selected_date,
                                     offset + _PAGE_SIZE, newest=False)
    if step < 0 and offset > 0:
        previous_offset = max(0, offset - _PAGE_SIZE)
        return await async_load_date(coordinator, session, base, selected_date,
                                     previous_offset, newest=True, latest_page=False)

    date_index = options.index(selected_date)
    candidates = options[date_index + 1:] if step > 0 else list(reversed(options[:date_index]))
    for candidate in candidates:
        try:
            if await async_load_date(coordinator, session, base, candidate, newest=step < 0):
                return True
        except Exception as exc:
            publish_archive(coordinator, error=str(exc))
            return False
    return False
