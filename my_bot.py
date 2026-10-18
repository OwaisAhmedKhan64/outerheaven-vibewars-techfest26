"""
my_bot.py - Vibe Wars tournament bot (action protocol 2.0)

PRIORITY ORDER (top wins):
  0. SURVIVE   escape bombs / airstrikes, defend when a lethal hit is possible,
               heal, flee when weak
  1. KILL      melee finisher, railgun, ranged shots, offensive items
  2. OBJECTIVE Core (plant / defuse), banking cargo, kill-tags, resources, crates
  3. HUNT      stalk high-value targets
  4. POSITION  hold the centre

Only imports from vibe_sdk (Bot, Action, DIRECTION_DELTAS). No other imports.
No randomness, no clock: fully deterministic.
Every action is checked against energy / bounds / walls before it is returned.
"""

from vibe_sdk import Bot, Action, DIRECTION_DELTAS

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------
PREFERRED_ROLE = "HUNTER"   # change here to try HAULER / RUNNER / WARDEN / None

ORDER = ["NORTH", "NORTHEAST", "EAST", "SOUTHEAST",
         "SOUTH", "SOUTHWEST", "WEST", "NORTHWEST"]
_FALLBACK_DELTAS = {
    "NORTH": (0, -1), "NORTHEAST": (1, -1), "EAST": (1, 0),
    "SOUTHEAST": (1, 1), "SOUTH": (0, 1), "SOUTHWEST": (-1, 1),
    "WEST": (-1, 0), "NORTHWEST": (-1, -1),
}


def _delta(name):
    try:
        d = DIRECTION_DELTAS[name]
        return (int(d[0]), int(d[1]))
    except Exception:
        return _FALLBACK_DELTAS[name]


DELTA = dict((n, _delta(n)) for n in ORDER)
NAME_OF = dict((v, k) for k, v in DELTA.items())

COST_MOVE = 1
COST_ATTACK = 5
COST_SHOOT = 6
COST_SCAN = 8
COST_COLLECT = 2
COST_DEFEND = 2
COST_ABILITY = 10
COST_ITEM = 4

MELEE_MIN, MELEE_MAX = 16, 24
SHOT_MAX = 14
BLAST_DAMAGE = {"BOMB": (45, 25), "AIRSTRIKE": (40, 25), "ORBITAL": (60, 30)}


def cheb(a, b):
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def sign(v):
    return (v > 0) - (v < 0)


# --------------------------------------------------------------------------
# Per-turn context: parsed view + geometry helpers
# --------------------------------------------------------------------------
class _Ctx(object):
    def __init__(self, view):
        me = view["self"]
        self.view = view
        self.me = me
        self.my_id = me.get("id")
        self.pos = (int(me["x"]), int(me["y"]))
        self.hp = me.get("hp", 0) or 0
        self.max_hp = me.get("max_hp", 70) or 70
        self.energy = me.get("energy", 0) or 0
        self.protected = bool(me.get("protected"))
        self.item = me.get("item")
        self.ability_ready = bool(me.get("ability_ready")) and me.get("ability") == "SHIELD"

        board = view.get("board") or {}
        self.W = int(board.get("width", 12))
        self.H = int(board.get("height", 12))

        self.walls = set()
        for w in view.get("walls") or []:
            self.walls.add((int(w[0]), int(w[1])))

        base = me.get("base")
        if isinstance(base, dict):
            self.home = (int(base["x"]), int(base["y"]))
        elif base:
            self.home = (int(base[0]), int(base[1]))
        else:
            self.home = self.pos

        self.turn = view.get("turn", 0) or 0
        self.max_turns = view.get("max_turns", 40) or 40
        self.turns_left = self.max_turns - self.turn

        names = set()
        for ev in view.get("active_events") or []:
            if isinstance(ev, str):
                names.add(ev)
            elif isinstance(ev, dict):
                for v in ev.values():
                    if isinstance(v, str):
                        names.add(v)
        self.moon = "BLOOD_MOON" in names
        ot = view.get("overtime_turn", 32)
        self.overtime = ("OVERTIME" in names) or (ot is not None and self.turn >= ot)
        self.melee_max = int(MELEE_MAX * (1.5 if self.moon else 1))
        self.shot_max = int(SHOT_MAX * (1.5 if self.moon else 1))

        # hostile bots
        self.enemies = []
        for e in view.get("visible_enemies") or []:
            if e.get("id") == self.my_id:
                continue
            if e.get("x") is None or e.get("y") is None:
                continue
            self.enemies.append(e)
        self.enemy_cells = set((e["x"], e["y"]) for e in self.enemies)

        # blasts (bombs / airstrikes / orbitals)
        self.blasts = []
        for b in view.get("visible_bombs") or []:
            if b.get("x") is None or b.get("y") is None:
                continue
            det = b.get("turns_until_detonation")
            det = 3 if det is None else det
            rad = b.get("blast_radius")
            rad = 1 if rad is None else rad
            centre, edge = BLAST_DAMAGE.get(b.get("kind"), (45, 25))
            self.blasts.append((b["x"], b["y"], rad, det, centre, edge))
        self.haz2 = self._hazard_set(2)
        self.haz3 = self._hazard_set(3)
        # cells the pathfinder refuses to enter
        self.haz_block = self.haz3 if self.pos not in self.haz3 else self.haz2

        self._dm_me = None
        self._dm_home = None

    # ---- energy -----------------------------------------------------
    def can(self, cost):
        return self.energy >= cost

    # ---- hazards ----------------------------------------------------
    def _hazard_set(self, within):
        s = set()
        for (bx, by, rad, det, _c, _e) in self.blasts:
            if det <= within:
                for dx in range(-rad, rad + 1):
                    for dy in range(-rad, rad + 1):
                        x, y = bx + dx, by + dy
                        if 0 <= x < self.W and 0 <= y < self.H:
                            s.add((x, y))
        return s

    def danger(self, cell):
        """Worst-case blast damage at cell from blasts landing within 2 turns."""
        total = 0
        for (bx, by, rad, det, centre, edge) in self.blasts:
            if det <= 2 and cheb(cell, (bx, by)) <= rad:
                total += centre if cell == (bx, by) else edge
        return total

    def nearest_blast_distance(self, cell):
        best = 99
        for (bx, by, rad, det, _c, _e) in self.blasts:
            if det <= 2:
                best = min(best, cheb(cell, (bx, by)))
        return best

    def min_det_here(self, cell):
        best = 99
        for (bx, by, rad, det, _c, _e) in self.blasts:
            if cheb(cell, (bx, by)) <= rad:
                best = min(best, det)
        return best

    # ---- terrain ----------------------------------------------------
    def open_step(self, cell, dx, dy):
        nx, ny = cell[0] + dx, cell[1] + dy
        if not (0 <= nx < self.W and 0 <= ny < self.H):
            return None
        if (nx, ny) in self.walls:
            return None
        if dx and dy and (cell[0] + dx, cell[1]) in self.walls \
                and (cell[0], cell[1] + dy) in self.walls:
            return None  # squeeze rule
        return (nx, ny)

    def dist_map(self, start):
        d = {start: 0}
        q = [start]
        i = 0
        while i < len(q):
            cur = q[i]
            i += 1
            for name in ORDER:
                dx, dy = DELTA[name]
                n = self.open_step(cur, dx, dy)
                if n is not None and n not in d:
                    d[n] = d[cur] + 1
                    q.append(n)
        return d

    @property
    def dm_me(self):
        if self._dm_me is None:
            self._dm_me = self.dist_map(self.pos)
        return self._dm_me

    @property
    def dm_home(self):
        if self._dm_home is None:
            self._dm_home = self.dist_map(self.home)
        return self._dm_home

    def ray(self, start, name, n):
        dx, dy = DELTA[name]
        cells = []
        cur = start
        for _ in range(n):
            nxt = self.open_step(cur, dx, dy)
            if nxt is None:
                break
            cells.append(nxt)
            cur = nxt
        return cells

    def path_step(self, goal_fn, avoid):
        """BFS; returns the first direction name toward the nearest goal cell."""
        start = self.pos
        if goal_fn(start):
            return None
        seen = {start}
        first = {}
        q = [start]
        i = 0
        while i < len(q):
            cur = q[i]
            i += 1
            for name in ORDER:
                dx, dy = DELTA[name]
                n = self.open_step(cur, dx, dy)
                if n is None or n in seen or n in avoid:
                    continue
                seen.add(n)
                first[n] = name if cur == start else first[cur]
                if goal_fn(n):
                    return first[n]
                q.append(n)
        return None

    def move_toward(self, goal_fn):
        if not self.can(COST_MOVE):
            return None
        avoid = set(self.enemy_cells) | set(self.haz_block)
        name = self.path_step(goal_fn, avoid)
        if name is None:
            return None
        return Action.move(name)

    def move_to_cell(self, target):
        return self.move_toward(lambda c: c == target)

    # ---- threat model -----------------------------------------------
    def threat_at(self, cell):
        """Worst-case damage per turn at `cell` from visible bots."""
        if self.protected:
            return 0
        total = 0
        for e in self.enemies:
            ep = (e["x"], e["y"])
            d = cheb(cell, ep)
            if d <= 1:
                total += self.melee_max
            elif d <= 4:
                dx, dy = cell[0] - ep[0], cell[1] - ep[1]
                if dx == 0 or dy == 0 or abs(dx) == abs(dy):
                    name = NAME_OF.get((sign(dx), sign(dy)))
                    if name:
                        cells = self.ray(ep, name, d)
                        if len(cells) == d and cells[-1] == cell:
                            total += self.shot_max
        return total

    def nearest_enemy_dist(self, cell):
        if not self.enemies:
            return 99
        return min(cheb(cell, (e["x"], e["y"])) for e in self.enemies)

    def safest_step(self):
        """Neighbour cell that lowers threat (or increases distance); else None."""
        if not self.can(COST_MOVE):
            return None
        cur = (self.threat_at(self.pos), -self.nearest_enemy_dist(self.pos))
        best = None
        best_key = None
        for idx, name in enumerate(ORDER):
            dx, dy = DELTA[name]
            n = self.open_step(self.pos, dx, dy)
            if n is None or n in self.enemy_cells or n in self.haz3:
                continue
            key = (self.threat_at(n), -self.nearest_enemy_dist(n),
                   self.dm_home.get(n, 99), idx)
            if best_key is None or key < best_key:
                best_key = key
                best = name
        if best is None:
            return None
        if (best_key[0], best_key[1]) < cur:
            return best
        return None


# --------------------------------------------------------------------------
# The bot
# --------------------------------------------------------------------------
class MyBot(Bot):
    ABILITY = "SHIELD"
    ROLE = PREFERRED_ROLE

    # ------------------------------------------------------------------
    # Shop
    # ------------------------------------------------------------------
    def buy(self, shop):
        try:
            credits = int(shop.get("credits", 0))
            prices = shop.get("prices") or {}
            kit = "KIT_RAILGUN" if credits >= 5 else "KIT_MEDPACK"
            order = ["ARMOR", kit, "OVERCLOCK", "SCOPE", "QUICK_RESPAWN", "POCKETS"]
            items = []
            left = credits
            for name in order:
                price = prices.get(name)
                if price is None:
                    continue
                if price <= left:
                    items.append(name)
                    left -= price
            return {"role": PREFERRED_ROLE, "items": items}
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Decision entry point
    # ------------------------------------------------------------------
    def decide(self, view):
        try:
            c = _Ctx(view)
            action = self._think(c)
            if action is not None:
                return action
            return self._fallback(c)
        except Exception:
            return self._emergency(view)

    def _think(self, c):
        for stage in (self._survive, self._fight, self._ranged_and_items,
                      self._core, self._bank, self._tags, self._resources,
                      self._crates, self._stalk, self._idle):
            action = stage(c)
            if action is not None:
                return action
        return None

    # ==================================================================
    # TIER 0 - SURVIVAL
    # ==================================================================
    def _survive(self, c):
        # ---- 0a. incoming blast on my cell --------------------------
        if c.pos in c.haz2:
            cur = c.danger(c.pos)
            best = None
            best_key = None
            if c.can(COST_MOVE):
                for idx, name in enumerate(ORDER):
                    dx, dy = DELTA[name]
                    n = c.open_step(c.pos, dx, dy)
                    if n is None or n in c.enemy_cells:
                        continue
                    key = (c.danger(n), -c.nearest_blast_distance(n),
                           c.threat_at(n), idx)
                    if best_key is None or key < best_key:
                        best_key = key
                        best = name
            if best is not None and best_key[0] < cur:
                return Action.move(best)
            # cannot reduce damage by moving: mitigate if it lands next turn
            if c.min_det_here(c.pos) <= 1:
                if c.ability_ready and c.can(COST_ABILITY):
                    return Action.ability()
                if c.can(COST_DEFEND):
                    return Action.defend()

        # ---- 0b. lethal threat -> mitigate ---------------------------
        if not c.protected:
            threat = c.threat_at(c.pos)
            adjacent = any(cheb(c.pos, (e["x"], e["y"])) <= 1 for e in c.enemies)
            if threat > 0 and c.hp <= threat:
                if not adjacent:
                    step = c.safest_step()
                    if step:
                        return Action.move(step)
                if c.item == "OVERSHIELD" and not c.me.get("overshield_active") \
                        and c.can(COST_ITEM):
                    return Action.use_item()
                if c.ability_ready and c.can(COST_ABILITY):
                    return Action.ability()
                if c.can(COST_DEFEND):
                    return Action.defend()

        # ---- 0c. heal -------------------------------------------------
        if c.item == "MEDPACK" and c.can(COST_ITEM) and c.hp <= 35 \
                and (c.max_hp - c.hp) >= 20:
            return Action.use_item()

        # ---- 0d. flee when weak and enemies are close but not adjacent
        if not c.protected:
            flee_hp = 15 if c.overtime else 26
            near = [e for e in c.enemies if cheb(c.pos, (e["x"], e["y"])) <= 3]
            adjacent = [e for e in near if cheb(c.pos, (e["x"], e["y"])) <= 1]
            if c.hp <= flee_hp and near and not adjacent:
                if c.item == "SMOKE" and c.can(COST_ITEM) \
                        and c.nearest_enemy_dist(c.pos) >= 2:
                    return Action.use_item()
                step = c.safest_step()
                if step:
                    return Action.move(step)
        return None

    # ==================================================================
    # TIER 1a - MELEE
    # ==================================================================
    def _fight(self, c):
        adjacent = [e for e in c.enemies if cheb(c.pos, (e["x"], e["y"])) == 1]
        targets = [e for e in adjacent if not e.get("protected")]
        if not targets:
            return None
        if c.can(COST_ATTACK):
            def key(e):
                reasons = e.get("mark_reasons") or []
                sure = 0 if e.get("hp", 99) <= MELEE_MIN else 1
                vip = 0 if (e.get("crowned") or e.get("carrying_core")
                            or "CROWN" in reasons or "CORE" in reasons
                            or "PLANTER" in reasons) else 1
                return (sure, vip, e.get("hp", 99), str(e.get("id")))
            target = min(targets, key=key)
            return Action.attack(target["id"])
        if c.can(COST_DEFEND):
            return Action.defend()
        return None

    # ==================================================================
    # TIER 1b - RANGED + ITEMS
    # ==================================================================
    def _ranged_and_items(self, c):
        # railgun: 25 damage to every bot on the whole line
        if c.item == "RAILGUN" and c.can(COST_ITEM):
            best = None
            best_score = 0
            for name in ORDER:
                cells = c.ray(c.pos, name, max(c.W, c.H))
                cellset = set(cells)
                hits = [e for e in c.enemies
                        if (e["x"], e["y"]) in cellset and not e.get("protected")]
                if not hits:
                    continue
                score = 0
                for e in hits:
                    score += 25
                    if e.get("hp", 99) <= 25:
                        score += 30
                if score > best_score:
                    best_score = score
                    best = name
            if best is not None:
                return Action.use_item(direction=best)

        # SHOOT: first bot on the line within 4 cells
        if c.can(COST_SHOOT + 2):
            best = None
            best_key = None
            for idx, name in enumerate(ORDER):
                cells = c.ray(c.pos, name, 4)
                first = None
                for i, cell in enumerate(cells):
                    for e in c.enemies:
                        if (e["x"], e["y"]) == cell:
                            first = (i + 1, e)
                            break
                    if first:
                        break
                if not first:
                    continue
                dist, e = first
                if dist < 2 or e.get("protected"):
                    continue
                key = (e.get("hp", 99), dist, idx)
                if best_key is None or key < best_key:
                    best_key = key
                    best = name
            if best is not None:
                return Action.shoot(best)

        # airstrike / orbital
        if c.item in ("AIRSTRIKE", "ORBITAL") and c.can(COST_ITEM):
            radius = 2 if c.item == "ORBITAL" else 1
            spot = self._blast_target(c, radius)
            if spot is not None:
                return Action.use_item(x=spot[0], y=spot[1])

        # reaper: double kill points while a fight is near
        if c.item == "REAPER" and not c.me.get("reaper_active") \
                and c.can(COST_ITEM + COST_ATTACK):
            if any(cheb(c.pos, (e["x"], e["y"])) <= 3 and not e.get("protected")
                   for e in c.enemies) and c.hp > c.threat_at(c.pos):
                return Action.use_item()

        # overshield when a fight is coming
        if c.item == "OVERSHIELD" and not c.me.get("overshield_active") \
                and c.can(COST_ITEM):
            if any(cheb(c.pos, (e["x"], e["y"])) <= 3 for e in c.enemies):
                return Action.use_item()

        # radar: scout when nobody is in sight
        if c.item == "RADAR" and not c.me.get("radar_active") and c.can(COST_ITEM + 5) \
                and not c.enemies and c.turn >= 6:
            return Action.use_item()
        return None

    def _blast_target(self, c, radius):
        best = None
        best_score = 0
        for e in c.enemies:
            if e.get("protected"):
                continue
            centre = (e["x"], e["y"])
            if cheb(centre, c.pos) < radius + 2:
                continue  # keep clear of my own blast
            hits = 0
            for o in c.enemies:
                if cheb(centre, (o["x"], o["y"])) <= radius:
                    hits += 1
            reasons = e.get("mark_reasons") or []
            score = hits * 100
            if e.get("carrying_core") or "CORE" in reasons or "PLANTER" in reasons:
                score += 60
            if e.get("crowned") or "CROWN" in reasons:
                score += 40
            score += max(0, 70 - e.get("hp", 70))
            if score > best_score:
                best_score = score
                best = centre
        return best

    # ==================================================================
    # TIER 2a - THE CORE
    # ==================================================================
    def _core(self, c):
        core = c.view.get("visible_core") or {}
        status = core.get("status")
        cx, cy = core.get("x"), core.get("y")
        pads = set()
        for p in c.view.get("uplink_pads") or []:
            pads.add((int(p[0]), int(p[1])))

        # carrying: run to the nearest uplink pad
        if c.me.get("carrying_core") or (status == "CARRIED"
                                         and core.get("carried_by") == c.my_id):
            if c.pos in pads:
                return Action.defend() if c.can(COST_DEFEND) else None
            return c.move_toward(lambda cell: cell in pads)

        if cx is None or cy is None:
            return None
        cpos = (int(cx), int(cy))

        if status == "GROUND":
            if c.hp < 35:
                return None
            if c.pos == cpos:
                if c.can(COST_COLLECT):
                    return Action.collect("CORE")
                return None
            d = c.dm_me.get(cpos)
            if d is not None and d <= 9 and c.turns_left > d + 6:
                return c.move_to_cell(cpos)
            return None

        if status == "PLANTED":
            if core.get("planted_by") == c.my_id:
                # guard my own plant: stay close, fight defusers
                if cheb(c.pos, cpos) > 2:
                    return c.move_toward(lambda cell: cheb(cell, cpos) <= 2)
                return None
            # enemy plant: defuse (needs 2 consecutive turns within 1 cell)
            if c.hp < 30:
                return None
            if cheb(c.pos, cpos) <= 1:
                return Action.defend() if c.can(COST_DEFEND) else None
            d = c.dm_me.get(cpos)
            if d is not None and d <= 8:
                return c.move_toward(lambda cell: cheb(cell, cpos) <= 1)
        return None

    # ==================================================================
    # TIER 2b - BANK CARGO
    # ==================================================================
    def _bank(self, c):
        units = c.me.get("cargo_units", 0) or 0
        if units <= 0:
            return None
        if c.pos == c.home:
            return None  # banks automatically at end of turn
        value = c.me.get("cargo_value", 0) or 0
        cap = c.me.get("cargo_capacity", 4) or 4
        d_home = c.dm_me.get(c.home)
        if d_home is None:
            return None
        threatened = any(cheb(c.pos, (e["x"], e["y"])) <= 3 for e in c.enemies)
        must = (c.overtime or units >= cap or value >= 30
                or c.turns_left <= d_home + 3
                or (threatened and value >= 12))
        if must:
            return c.move_to_cell(c.home)
        return None

    # ==================================================================
    # TIER 2c - KILL-CONFIRMED TAGS
    # ==================================================================
    def _tags(self, c):
        best = None
        best_d = 99
        for t in c.view.get("tags") or []:
            if t.get("x") is None or t.get("y") is None:
                continue
            tp = (int(t["x"]), int(t["y"]))
            d = cheb(c.pos, tp)
            left = t.get("turns_left")
            if d == 0 or d > 3:
                continue
            if left is not None and left < d:
                continue
            if tp in c.haz3 or tp in c.enemy_cells:
                continue
            if d < best_d:
                best_d = d
                best = tp
        if best is not None:
            return c.move_to_cell(best)
        return None

    # ==================================================================
    # TIER 2d - RESOURCES
    # ==================================================================
    def _resources(self, c):
        units = c.me.get("cargo_units", 0) or 0
        cap = c.me.get("cargo_capacity", 4) or 4
        if units >= cap:
            return None
        best = None
        best_score = 0
        best_d = 0
        for r in c.view.get("visible_resources") or []:
            if r.get("x") is None or r.get("y") is None:
                continue
            rp = (int(r["x"]), int(r["y"]))
            if rp in c.haz3:
                continue
            d = c.dm_me.get(rp)
            dh = c.dm_home.get(rp)
            if d is None or dh is None:
                continue
            if d + 1 + dh > c.turns_left - 1:
                continue
            if d > 8:
                continue
            if d > 0 and rp in c.enemy_cells:
                continue
            score = float(r.get("value", 1)) / (d + 1.5)
            if score > best_score:
                best_score = score
                best = r
                best_d = d
        if best is None:
            return None
        rp = (int(best["x"]), int(best["y"]))
        if best_d == 0:
            if c.can(COST_COLLECT):
                return Action.collect(best["id"])
            return None
        return c.move_to_cell(rp)

    # ==================================================================
    # TIER 2e - CRATES & LEGENDARY DROP
    # ==================================================================
    def _crates(self, c):
        crates = c.view.get("crates") or []
        for cr in crates:
            if (cr.get("x"), cr.get("y")) == c.pos and c.can(COST_COLLECT):
                if c.item is None or cr.get("legendary"):
                    return Action.collect(cr["id"])
        wants = []
        for cr in crates:
            if cr.get("x") is None or cr.get("y") is None:
                continue
            cp = (int(cr["x"]), int(cr["y"]))
            if cp == c.pos or cp in c.haz3 or cp in c.enemy_cells:
                continue
            d = c.dm_me.get(cp)
            if d is None:
                continue
            if cr.get("legendary"):
                if d <= 9:
                    wants.append((d - 3, cp))
            elif c.item is None and d <= 6 and c.turns_left > d + 3:
                wants.append((d, cp))
        if wants:
            wants.sort()
            return c.move_to_cell(wants[0][1])
        # heading to the legendary landing zone during the warning
        inc = c.view.get("legendary_incoming")
        if inc and inc.get("x") is not None and c.hp >= 30:
            lp = (int(inc["x"]), int(inc["y"]))
            d = c.dm_me.get(lp)
            if d is not None and d <= 8 and c.pos != lp:
                return c.move_to_cell(lp)
        return None

    # ==================================================================
    # TIER 3 - STALK HIGH-VALUE TARGETS
    # ==================================================================
    def _stalk(self, c):
        if c.hp < 35 and not c.overtime:
            return None
        best = None
        best_score = -1e9
        for e in c.enemies:
            if e.get("protected"):
                continue
            ep = (e["x"], e["y"])
            d = cheb(c.pos, ep)
            reasons = e.get("mark_reasons") or []
            vip = bool(e.get("crowned") or e.get("carrying_core")
                       or "CROWN" in reasons or "CORE" in reasons
                       or "PLANTER" in reasons)
            if d > 7 and not (vip and d <= 12):
                continue
            # avoid walking into a crowd
            crowd = sum(1 for o in c.enemies
                        if cheb(ep, (o["x"], o["y"])) <= 2)
            if crowd >= 3 and not c.overtime:
                continue
            score = 0
            if e.get("crowned") or "CROWN" in reasons:
                score += 50
            if e.get("carrying_core") or "CORE" in reasons:
                score += 60
            if "PLANTER" in reasons:
                score += 45
            if "ON_FIRE" in reasons:
                score += 20
            if "LOUD" in reasons:
                score += 8
            if e.get("nemesis") or e.get("revenge"):
                score += 15
            score += max(0, 70 - e.get("hp", 70)) * 0.6
            score += (e.get("cargo_value", 0) or 0) * 0.4
            score -= d * 4
            if score > best_score:
                best_score = score
                best = ep
        if best is None:
            return None
        return c.move_toward(lambda cell: cheb(cell, best) <= 1)

    # ==================================================================
    # TIER 4 - HOLD THE CENTRE
    # ==================================================================
    def _idle(self, c):
        mx, my = c.W // 2, c.H // 2
        centre = [(mx - 1, my - 1), (mx, my - 1), (mx - 1, my), (mx, my)]
        centre = [p for p in centre if p not in c.walls]
        if c.pos not in centre and centre:
            reachable = [(c.dm_me.get(p), p) for p in centre if c.dm_me.get(p) is not None]
            if reachable:
                reachable.sort()
                step = c.move_to_cell(reachable[0][1])
                if step is not None:
                    return step
        # holding: scout when rich in energy, otherwise brace
        if c.energy >= 30 and not c.me.get("scan_active") and c.can(COST_SCAN):
            return Action.scan()
        if c.can(COST_DEFEND):
            return Action.defend()
        return None

    # ==================================================================
    # Fallbacks (always return something legal-looking)
    # ==================================================================
    def _fallback(self, c):
        if c.can(COST_MOVE):
            for name in ORDER:
                dx, dy = DELTA[name]
                n = c.open_step(c.pos, dx, dy)
                if n is not None and n not in c.enemy_cells and n not in c.haz2:
                    return Action.move(name)
        if c.can(COST_DEFEND):
            return Action.defend()
        for name in ORDER:
            dx, dy = DELTA[name]
            nx, ny = c.pos[0] + dx, c.pos[1] + dy
            if 0 <= nx < c.W and 0 <= ny < c.H:
                return Action.move(name)
        return Action.defend()

    def _emergency(self, view):
        try:
            me = view["self"]
            x, y = int(me["x"]), int(me["y"])
            board = view.get("board") or {}
            w, h = int(board.get("width", 12)), int(board.get("height", 12))
            energy = me.get("energy", 0) or 0
            if energy >= COST_DEFEND:
                return Action.defend()
            for name in ORDER:
                dx, dy = DELTA[name]
                if 0 <= x + dx < w and 0 <= y + dy < h:
                    return Action.move(name)
        except Exception:
            pass
        return Action.defend()