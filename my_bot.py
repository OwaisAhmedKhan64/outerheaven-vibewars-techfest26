"""
my_bot.py - Vibe Wars tournament bot
Strategy: Safe Hauler (self-contained: own pathfinding, no extra files)

Plan:
  * Collect resources, avoid enemies, and bank in loads of 4+ units
    (Hauler pays 1.25x for 3 units and 1.5x for 4 or more).
  * Patrol the inner arena to find resources and supply waves.
  * Fight only when cornered or for an easy kill.
  * Grab and plant the Core when it is close and nobody is around.
  * Always bank before the match ends (unbanked cargo scores 0).

Safety rules this file follows:
  * At most two breadth-first searches per turn (144 cells) -> a few ms.
  * No randomness, no time calls, no file access -> deterministic.
  * Every action is checked against energy / range / board bounds first.
  * decide() never raises: any bug falls back to a safe legal action.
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
    ROLE = "HAULER"

    # ==================================================================
    # SHOP PHASE
    # ==================================================================
    def buy(self, shop):
        """POCKETS (more cargo) first, then ARMOR, SCOPE, MEDPACK."""
        try:
            credits = int(shop.get("credits", 0))
            prices = shop.get("prices", {})
            items, total = [], 0
            for name in ("POCKETS", "ARMOR", "SCOPE", "KIT_MEDPACK"):
                price = prices.get(name)
                if price is not None and total + price <= credits:
                    items.append(name)
                    total += price
            return {"role": "HAULER", "items": items}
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
        """Flood fill: (steps to each reachable cell, first direction to it)."""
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
            if me.get("energy", 0) >= 2:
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
        ability_ready = bool(me.get("ability_ready")) and self.ABILITY is not None
        item = _name_of(me.get("item"))
        units = me.get("cargo_units", 0)
        capacity = me.get("cargo_capacity", 5)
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
        live = [e for e in enemies if not e.get("protected", False)]

        sure_melee = 24 if blood else 16
        likely_melee = 32 if blood else 21
        sure_shot = 15 if blood else 10
        danger_hp = 36 if blood else 24

        def threat_within(n):
            return any(_cheb(pos, (e["x"], e["y"])) <= n for e in live)

        # ---------------- blast zones (bombs, airstrikes, orbitals) -----
        hazard = set()
        cover = []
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

        # ---------------- searches: "safe" avoids cells next to enemies -
        hard = (epos | hazard) - {pos}
        near_enemy = set()
        for e in live:
            ex, ey = e["x"], e["y"]
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    near_enemy.add((ex + dx, ey + dy))
        soft = (hard | near_enemy) - {pos}
        dist_s, first_s = self._bfs(pos, walls, soft, W, H)
        dist, first = self._bfs(pos, walls, hard, W, H)

        def approach(target, stop=0, safe_only=False):
            """First direction toward a cell (or to within `stop` of it)."""
            if _cheb(pos, target) <= stop:
                return None
            maps = [(dist_s, first_s)] if safe_only else [(dist_s, first_s), (dist, first)]
            for dm, fm in maps:
                best = None
                for cell, d in dm.items():
                    if d > 0 and _cheb(cell, target) <= stop:
                        key = (d, cell)
                        if best is None or key < best:
                            best = key
                if best:
                    return fm[best[1]]
            return None

        def go(target, stop=0, safe_only=False):
            if energy < 1:
                return None
            d = approach(target, stop, safe_only)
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

        # ---------------- 3. melee (melee hits even if we walk away) ----
        if attackable and energy >= 5:
            finish = [e for e in attackable if e.get("hp", 999) <= likely_melee]
            pool = finish or (attackable if hp >= 35 else [])
            if pool:
                t = min(pool, key=lambda e: (e.get("hp", 999), str(e.get("id"))))
                return Action.attack(t["id"])
        if adjacent and energy >= 2 and hp < 35:
            return Action.defend()

        # ---------------- 4. railgun (only if we hold one) --------------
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

        # ---------------- 5. shoot only for a sure kill -----------------
        if energy >= 6:
            by_cell = {(e["x"], e["y"]): e for e in enemies}
            lethal = None
            for name in DIRECTION_DELTAS:
                for cell in self._ray(pos, name, 4, walls, W, H):
                    e = by_cell.get(cell)
                    if e is None:
                        continue
                    if (not e.get("protected", False) and e.get("in_vision", True)
                            and e.get("hp", 999) <= sure_shot):
                        lethal = lethal or name
                    break  # first bot on the line absorbs the shot
            if lethal:
                return Action.shoot(lethal)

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
            if (status == "GROUND" and (core.get("x"), core.get("y")) == pos
                    and not threat_within(4) and hp >= 35):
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

        # ---------------- 9. kill tags lying right next to us -----------
        tags = [t for t in (view.get("tags") or [])
                if _cheb(pos, (t["x"], t["y"])) <= 2
                and t.get("turns_left", 99) >= _cheb(pos, (t["x"], t["y"]))
                and not threat_within(1)]
        if tags:
            t = min(tags, key=lambda t: (_cheb(pos, (t["x"], t["y"])), t["x"], t["y"]))
            mv = go((t["x"], t["y"]), 0, True)
            if mv:
                return mv

        # ---------------- 10. use special items -------------------------
        if energy >= 4:
            close = [e for e in live if _cheb(pos, (e["x"], e["y"])) <= 3]
            if item in ("REAPER", "OVERSHIELD") and close:
                return Action.use_item()
            if item == "SMOKE" and close and units >= 2:
                return Action.use_item()
            if item == "RADAR" and not enemies and turn >= 8:
                return Action.use_item()

        # ---------------- 11. bank the load -----------------------------
        if units > 0 and pos != base:
            want_bank = (
                units >= 4                                  # 1.5x bonus
                or units >= capacity
                or (units >= 3 and (overtime or threat_within(4)))  # 1.25x bonus
                or (units >= 2 and threat_within(3))        # danger: do not lose it
                or (overtime and units >= 2)
            )
            if want_bank:
                mv = go(base)
                if mv:
                    return mv

        # ---------------- 12. the Core (only when close and calm) -------
        if hp >= 35 and units <= 2 and core.get("x") is not None:
            cpos = (core["x"], core["y"])
            if (status == "GROUND" and turn >= 8 and _cheb(pos, cpos) <= 4
                    and not threat_within(4)):
                mv = go(cpos, 0, True)
                if mv:
                    return mv

        # ---------------- 13. resources ---------------------------------
        if units < capacity:
            cands = []
            for r in (view.get("visible_resources") or []):
                cell = (r["x"], r["y"])
                if cell == pos or cell not in dist_s:      # skip cells next to enemies
                    continue
                d = dist_s[cell]
                if d > 8:
                    continue
                if turn + d + _cheb(cell, base) + 2 >= max_turns:
                    continue                                # could not bank it in time
                value = r.get("value", 1)
                cands.append((-(value / (d + 1.0)), d, str(r.get("id")), cell))
            if cands:
                cands.sort()
                mv = go(cands[0][3], 0, True)
                if mv:
                    return mv

        # ---------------- 14. nothing to collect: bank what we have ----
        if units >= 2 and pos != base:
            mv = go(base)
            if mv:
                return mv
        if units >= 1 and pos != base and (overtime or turn >= 24):
            mv = go(base)
            if mv:
                return mv

        # ---------------- 15. nearby crates ----------------------------
        if item is None and not threat_within(3):
            crates = [c for c in (view.get("crates") or [])
                      if (c["x"], c["y"]) in dist_s and (c["x"], c["y"]) != pos
                      and dist_s[(c["x"], c["y"])] <= 4]
            if crates:
                c = min(crates, key=lambda c: (dist_s[(c["x"], c["y"])], str(c.get("id"))))
                mv = go((c["x"], c["y"]), 0, True)
                if mv:
                    return mv

        # ---------------- 16. patrol the inner arena to find resources --
        a = max(1, W // 4)
        b = W - 1 - a
        c2 = max(1, H // 4)
        d2 = H - 1 - c2
        pts = [(a, c2), (b, c2), (b, d2), (a, d2)]
        idx = getattr(self, "_pi", None)
        if idx is None:
            idx = min(range(len(pts)), key=lambda i: (_cheb(base, pts[i]), i))
        arrived = False
        if _cheb(pos, pts[idx]) <= 1:
            idx = (idx + 1) % len(pts)
            arrived = True
        self._pi = idx
        if arrived and energy >= 25 and not threat_within(4):
            return Action.scan()  # wider look from here on the next turn
        for k in range(len(pts)):
            i = (idx + k) % len(pts)
            mv = go(pts[i], 1)
            if mv:
                self._pi = i
                return mv

        if energy >= 2:
            return Action.defend()
        return None  # -> safe fallback