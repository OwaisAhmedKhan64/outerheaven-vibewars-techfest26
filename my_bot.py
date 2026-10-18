"""
my_bot.py - Vibe Wars tournament bot
Strategy: Apex Hunter (self-contained: own pathfinding, no extra files)

Design rules this file follows:
  * ONE breadth-first search per turn (about 144 cells) -> well under 200 ms.
  * No randomness, no time calls, no file access -> fully deterministic.
  * Every action is checked against energy / range / board bounds first.
  * decide() can never raise: any bug falls back to a safe legal action.
"""

"""
OUTPUT
(.venv) PS D:\outerheaven-vibewars-techfest26> python play.py --seeds 40              

40 maps
  wins            11/40
  placements      1st=11 2nd=12 3rd=8 4th=9
  avg score       249.5
  avg banked      16.8
  avg unbanked    8.4  (still carried at the end: scores nothing)
  avg K/D/A       2.1 / 1.2 / 0.1

"""

from collections import deque

from vibe_sdk import Action, Bot, DIRECTION_DELTAS


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------
def _cheb(a, b):
    """Chebyshev distance (the game's distance)."""
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def _name_of(value):
    """Turn an item/event entry (string or dict) into an upper-case name."""
    if value is None:
        return None
    if isinstance(value, str):
        return value.upper()
    if isinstance(value, dict):
        for key in ("type", "name", "kind", "id"):
            v = value.get(key)
            if isinstance(v, str):
                return v.upper()
    return str(value).upper()


def _xy(value, default=(0, 0)):
    """Read a position given as {'x':..,'y':..} or [x, y]."""
    if isinstance(value, dict):
        return (value.get("x", default[0]), value.get("y", default[1]))
    try:
        return (value[0], value[1])
    except Exception:
        return default


class MyBot(Bot):
    ABILITY = "SHIELD"
    ROLE = "HUNTER"

    # ==================================================================
    # SHOP PHASE
    # ==================================================================
    def buy(self, shop):
        """ARMOR first, then a railgun or scope. Never spends more than we have."""
        try:
            credits = int(shop.get("credits", 0))
            prices = shop.get("prices", {})

            if credits >= 7:
                wanted = ["ARMOR", "KIT_RAILGUN", "SCOPE"]
            elif credits >= 5:
                wanted = ["ARMOR", "KIT_RAILGUN"]
            elif credits == 4:
                wanted = ["ARMOR", "SCOPE"]
            elif credits == 3:
                wanted = ["KIT_RAILGUN"]
            elif credits >= 2:
                wanted = ["ARMOR"]
            else:
                wanted = []

            items, total = [], 0
            for name in wanted:
                price = prices.get(name)
                if price is not None and total + price <= credits:
                    items.append(name)
                    total += price
            return {"role": "HUNTER", "items": items}
        except Exception:
            return None  # keep ROLE, buy nothing

    # ==================================================================
    # GEOMETRY / PATHFINDING
    # ==================================================================
    @staticmethod
    def _neighbors(cell, walls, W, H):
        """All cells one legal step away (bounds, walls, squeeze rule)."""
        cx, cy = cell
        for name, (dx, dy) in DIRECTION_DELTAS.items():
            nx, ny = cx + dx, cy + dy
            if not (0 <= nx < W and 0 <= ny < H):
                continue
            if (nx, ny) in walls:
                continue
            if dx != 0 and dy != 0 and (cx + dx, cy) in walls and (cx, cy + dy) in walls:
                continue  # cannot slip between two touching wall corners
            yield name, (nx, ny)

    def _bfs(self, start, walls, blocked, W, H):
        """
        Flood fill from `start`.
        Returns (dist, first): steps to every reachable cell, and the first
        direction to take from `start` to get there.
        """
        dist = {start: 0}
        first = {start: None}
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            for name, nxt in self._neighbors(cur, walls, W, H):
                if nxt in dist or nxt in blocked:
                    continue
                dist[nxt] = dist[cur] + 1
                first[nxt] = name if cur == start else first[cur]
                queue.append(nxt)
        return dist, first

    @staticmethod
    def _ray(start, name, max_range, walls, W, H):
        """Cells a shot travels along `name` (stops at walls, edge, squeeze)."""
        dx, dy = DIRECTION_DELTAS[name]
        cx, cy = start
        path = []
        for _ in range(max_range):
            nx, ny = cx + dx, cy + dy
            if not (0 <= nx < W and 0 <= ny < H) or (nx, ny) in walls:
                break
            if dx != 0 and dy != 0 and (cx + dx, cy) in walls and (cx, cy + dy) in walls:
                break
            path.append((nx, ny))
            cx, cy = nx, ny
        return path

    # ==================================================================
    # DECISION ENTRY POINT (never raises)
    # ==================================================================
    def decide(self, view):
        try:
            action = self._decide(view)
            if action is not None:
                return action
        except Exception:
            pass
        return self._safe_fallback(view)

    def _safe_fallback(self, view):
        try:
            me = view["self"]
            energy = me.get("energy", 0)
            if energy >= 2:
                return Action.defend()
            board = view.get("board") or {}
            W, H = board.get("width", 12), board.get("height", 12)
            walls = {(w[0], w[1]) for w in view.get("walls", [])}
            for name, nxt in self._neighbors((me["x"], me["y"]), walls, W, H):
                return Action.move(name)
        except Exception:
            pass
        return Action.defend()

    # ==================================================================
    # MAIN LOGIC
    # ==================================================================
    def _decide(self, view):
        me = view["self"]
        pos = (me["x"], me["y"])
        energy = me.get("energy", 0)
        hp = me.get("hp", 0)
        max_hp = me.get("max_hp", 70)
        my_id = me.get("id")
        ability_ready = bool(me.get("ability_ready")) and self.ABILITY is not None
        item = _name_of(me.get("item"))
        units = me.get("cargo_units", 0)
        capacity = me.get("cargo_capacity", 4)
        base = _xy(me.get("base"), pos)

        board = view.get("board") or {}
        W, H = board.get("width", 12), board.get("height", 12)
        turn = view.get("turn", 0)
        max_turns = view.get("max_turns", 40)
        walls = {(w[0], w[1]) for w in view.get("walls", [])}

        events = {_name_of(e) for e in (view.get("active_events") or [])}
        blood = "BLOOD_MOON" in events
        overtime = "OVERTIME" in events or turn >= view.get("overtime_turn", 32)

        enemies = list(view.get("visible_enemies") or [])
        epos = {(e["x"], e["y"]) for e in enemies}

        # Damage thresholds (attack 16-24, shoot 10-14, x1.5 in Blood Moon)
        sure_melee = 24 if blood else 16
        likely_melee = 32 if blood else 21
        sure_shot = 15 if blood else 10
        danger_hp = 36 if blood else 24

        # ---------------- blast zones (bombs, airstrikes, orbitals) -----
        hazard = set()
        cover = []  # (cells, turns_until_detonation)
        for b in view.get("visible_bombs") or []:
            r = int(b.get("blast_radius", 1))
            det = b.get("turns_until_detonation", 3)
            cells = {(b["x"] + dx, b["y"] + dy)
                     for dx in range(-r, r + 1) for dy in range(-r, r + 1)}
            hazard |= cells
            cover.append((cells, det))

        # ---------------- 1. get out of a blast, or brace for it --------
        if pos in hazard:
            dmin = min(det for cells, det in cover if pos in cells)
            dist_e, first_e = self._bfs(pos, walls, epos - {pos}, W, H)
            safe = sorted((d, c) for c, d in dist_e.items() if c not in hazard and d >= 1)
            if safe and energy >= 1:
                steps, cell = safe[0]
                if steps <= dmin or dmin > 1:
                    return Action.move(first_e[cell])
            if ability_ready and energy >= 10:
                return Action.ability()  # SHIELD
            if energy >= 2:
                return Action.defend()

        # ---------------- one search for the whole turn -----------------
        blocked = (epos | hazard) - {pos}
        dist, first = self._bfs(pos, walls, blocked, W, H)

        def approach(target, stop=0):
            """First direction toward a cell (or to within `stop` of it)."""
            if _cheb(pos, target) <= stop:
                return None
            best = None
            for cell, d in dist.items():
                if d > 0 and _cheb(cell, target) <= stop:
                    key = (d, cell)
                    if best is None or key < best:
                        best = key
            return first[best[1]] if best else None

        def go(target, stop=0):
            if energy < 1:
                return None
            d = approach(target, stop)
            return Action.move(d) if d else None

        adjacent = [e for e in enemies if _cheb(pos, (e["x"], e["y"])) == 1]
        attackable = [e for e in adjacent if not e.get("protected", False)]

        # ---------------- 2. low health with an enemy next to us --------
        if hp <= danger_hp and adjacent:
            if energy >= 5:
                kill = [e for e in attackable if e.get("hp", 999) <= sure_melee]
                if kill:
                    t = min(kill, key=lambda e: (e.get("hp", 999), str(e.get("id"))))
                    return Action.attack(t["id"])
            if ability_ready and energy >= 10:
                return Action.ability()  # SHIELD (-70%)
            if item == "MEDPACK" and energy >= 4:
                return Action.use_item()
            if energy >= 2:
                return Action.defend()

        if item == "MEDPACK" and hp <= 30 and max_hp - hp >= 25 and energy >= 4:
            return Action.use_item()

        # ---------------- 3. melee ---------------------------------------
        if attackable and energy >= 5:
            finish = [e for e in attackable if e.get("hp", 999) <= likely_melee]
            pool = finish or (attackable if hp >= 35 else [])
            if pool:
                t = min(pool, key=lambda e: (e.get("hp", 999), str(e.get("id"))))
                return Action.attack(t["id"])
        if adjacent and energy >= 2 and hp < 35:
            return Action.defend()

        # ---------------- 4. railgun (hits EVERY bot on the line) -------
        if item == "RAILGUN" and energy >= 4:
            best_dir, best_hits = None, 0
            for name in DIRECTION_DELTAS:
                line = self._ray(pos, name, max(W, H), walls, W, H)
                hits = sum(1 for e in enemies
                           if (e["x"], e["y"]) in line
                           and e.get("in_vision", True)
                           and not e.get("protected", False))
                if hits > best_hits:
                    best_dir, best_hits = name, hits
            if best_dir:
                return Action.use_item(direction=best_dir)

        # ---------------- 5. shoot (first bot on the line only) ---------
        if energy >= 6:
            by_cell = {(e["x"], e["y"]): e for e in enemies}
            lethal = None
            chip = None
            for name in DIRECTION_DELTAS:
                for cell in self._ray(pos, name, 4, walls, W, H):
                    e = by_cell.get(cell)
                    if e is None:
                        continue
                    if not e.get("protected", False) and e.get("in_vision", True):
                        if e.get("hp", 999) <= sure_shot:
                            lethal = lethal or name
                        elif _cheb(pos, cell) >= 2:
                            chip = chip or name
                    break  # first bot on the line absorbs the shot
            if lethal:
                return Action.shoot(lethal)
            if chip and energy >= 30 and hp >= 35:
                return Action.shoot(chip)

        # ---------------- 6. time-critical banking ----------------------
        d_home = dist.get(base, _cheb(pos, base))
        if units > 0 and pos != base and turn + d_home + 2 >= max_turns:
            mv = go(base)
            if mv:
                return mv

        # ---------------- 7. carrying the Core: plant it ----------------
        core = view.get("visible_core") or {}
        status = core.get("status")
        if me.get("carrying_core"):
            pads = [tuple(p) for p in (view.get("uplink_pads") or [])]
            pads = [p for p in pads if p in dist]
            if pads:
                pad = min(pads, key=lambda p: (dist[p], p))
                mv = go(pad)
                if mv:
                    return mv

        # ---------------- 8. collect what we stand on -------------------
        if energy >= 2:
            if status == "GROUND" and (core.get("x"), core.get("y")) == pos:
                return Action.collect("CORE")
            if units < capacity:
                here = [r for r in (view.get("visible_resources") or [])
                        if (r["x"], r["y"]) == pos]
                if here:
                    r = max(here, key=lambda r: (r.get("value", 0), str(r.get("id"))))
                    return Action.collect(r["id"])
            if item is None:
                here = [c for c in (view.get("crates") or []) if (c["x"], c["y"]) == pos]
                if here:
                    return Action.collect(here[0]["id"])

        # ---------------- 9. kill tags (+15 / +10) ----------------------
        tags = [t for t in (view.get("tags") or [])
                if _cheb(pos, (t["x"], t["y"])) <= 3
                and t.get("turns_left", 99) >= _cheb(pos, (t["x"], t["y"]))]
        if tags:
            t = min(tags, key=lambda t: (_cheb(pos, (t["x"], t["y"])), t["x"], t["y"]))
            mv = go((t["x"], t["y"]))
            if mv:
                return mv

        # ---------------- 10. use special items -------------------------
        if energy >= 4:
            near = [e for e in enemies
                    if _cheb(pos, (e["x"], e["y"])) <= 3 and not e.get("protected", False)]
            if item in ("REAPER", "OVERSHIELD") and near:
                return Action.use_item()
            if item == "RADAR" and not enemies and turn >= 8:
                return Action.use_item()
            if item in ("AIRSTRIKE", "ORBITAL"):
                min_d = 3 if item == "AIRSTRIKE" else 4  # stay outside our own blast
                far = [e for e in enemies
                       if e.get("in_vision", True) and not e.get("protected", False)
                       and _cheb(pos, (e["x"], e["y"])) >= min_d]
                if far:
                    t = min(far, key=lambda e: (_cheb(pos, (e["x"], e["y"])), str(e.get("id"))))
                    return Action.use_item(x=int(t["x"]), y=int(t["y"]))

        # ---------------- 11. bank a full / decent load -----------------
        if units > 0 and pos != base and (units >= capacity or units >= 3 or (overtime and units >= 1)):
            mv = go(base)
            if mv:
                return mv

        # ---------------- 12. the Core ----------------------------------
        if hp >= 35 and core.get("x") is not None:
            cpos = (core["x"], core["y"])
            if status == "GROUND" and turn >= 8 and _cheb(pos, cpos) <= 6:
                mv = go(cpos)
                if mv:
                    return mv
            if status == "PLANTED" and str(core.get("planted_by")) != str(my_id) \
                    and _cheb(pos, cpos) <= 8:
                if _cheb(pos, cpos) <= 1:
                    if energy >= 2:
                        return Action.defend()  # hold position to defuse
                else:
                    mv = go(cpos, 1)
                    if mv:
                        return mv

        # ---------------- 13. hunt the best target ----------------------
        if hp >= 35:
            targets = [e for e in enemies if not e.get("protected", False)]

            def bounty(e):
                reasons = e.get("mark_reasons") or []
                s = 0
                if "CROWN" in reasons or e.get("crowned"):
                    s += 50
                if "CORE" in reasons or e.get("carrying_core"):
                    s += 40
                if e.get("hp", 99) <= 30:
                    s += 35
                if "LOUD" in reasons:
                    s += 20
                if "CARGO" in reasons:
                    s += 15
                s -= _cheb(pos, (e["x"], e["y"])) * 3
                return s

            worth = [e for e in targets
                     if _cheb(pos, (e["x"], e["y"])) <= 6
                     or e.get("carrying_core") or e.get("crowned")]
            if worth:
                best = max(worth, key=lambda e: (bounty(e), str(e.get("id"))))
                mv = go((best["x"], best["y"]), 1)
                if mv:
                    return mv

        # ---------------- 14. resources ---------------------------------
        if units < capacity:
            res = [r for r in (view.get("visible_resources") or [])
                   if (r["x"], r["y"]) in dist and dist[(r["x"], r["y"])] <= 6
                   and (r["x"], r["y"]) != pos]
            if res:
                r = min(res, key=lambda r: (dist[(r["x"], r["y"])], -r.get("value", 0), str(r.get("id"))))
                mv = go((r["x"], r["y"]))
                if mv:
                    return mv

        # ---------------- 15. crates ------------------------------------
        crates = [c for c in (view.get("crates") or [])
                  if (c["x"], c["y"]) in dist and (c["x"], c["y"]) != pos
                  and (item is None or c.get("legendary"))]
        if crates:
            c = min(crates, key=lambda c: (dist[(c["x"], c["y"])], str(c.get("id"))))
            if dist[(c["x"], c["y"])] <= 8:
                mv = go((c["x"], c["y"]))
                if mv:
                    return mv

        # ---------------- 16. bank leftovers ----------------------------
        if units > 0 and pos != base:
            mv = go(base)
            if mv:
                return mv

        # ---------------- 17. wait in the middle ------------------------
        mid = [(W // 2 - 1, H // 2 - 1), (W // 2, H // 2 - 1),
               (W // 2 - 1, H // 2), (W // 2, H // 2)]
        centre = min(mid, key=lambda c: (_cheb(pos, c), c))
        mv = go(centre, 1)
        if mv:
            return mv

        if energy >= 35:
            return Action.scan()
        if energy >= 2:
            return Action.defend()
        return None  # -> safe fallback