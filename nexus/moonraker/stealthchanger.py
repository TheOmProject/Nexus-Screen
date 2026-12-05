"""StealthChanger capability detection (klipper-toolchanger `toolchanger` + `tool <name>` objects)."""


def detect(objects):
    return "toolchanger" in objects


def query_objects(objects):
    if not detect(objects):
        return []
    return ["toolchanger"] + sorted(o for o in objects if o.startswith("tool "))


def parse(status, meta=None):
    """Return {"tools", "active", "status", "details": [...]} or None.

    `meta` holds per-tool colour/material kept by Nexus Screen in Moonraker's
    database (klipper-toolchanger itself has no such fields).
    """
    tc = status.get("toolchanger")
    if not tc:
        return None
    meta = meta or {}
    raw = list(tc.get("tool_names") or [])
    numbers = list(tc.get("tool_numbers") or [])
    if not raw and numbers:
        raw = [f"T{n}" for n in numbers]
    if not raw:
        return None
    # klipper-toolchanger reports full object names ("tool T0") in tool_names and tool; older builds and
    # some configs report bare names ("T0"). Work with both: object name for lookups, short name for display.
    objects = [n if n.startswith("tool ") else f"tool {n}" for n in raw]
    names = [o[5:] for o in objects]
    active = None
    current = tc.get("tool_number")
    if current is not None and current in numbers:
        active = numbers.index(current)
    elif tc.get("tool") in raw + objects + names:
        active = (raw + objects + names).index(tc["tool"]) % len(raw)
    details = []
    for i, name in enumerate(names):
        obj = status.get(objects[i], {})
        m = meta.get(name) or meta.get(objects[i]) or {}  # colour/material saved under either key
        details.append({
            "name": name,
            "number": numbers[i] if i < len(numbers) else obj.get("tool_number", i),
            "extruder": obj.get("extruder") or ("extruder" if i == 0 else f"extruder{i}"),
            "fan": obj.get("fan"),  # the tool's part fan (fan_generic name), when klipper-toolchanger reports it
            "state": "Active" if i == active else "Docked",
            "color": m.get("color", "#8A8D91"),
            "material": m.get("material", "--"),
        })
    return {"tools": names, "active": active, "status": tc.get("status", ""), "details": details}
