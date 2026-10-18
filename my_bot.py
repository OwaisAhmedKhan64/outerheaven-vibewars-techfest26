"""
my_bot.py - Vibe Wars Tournament Bot
Strategy: Apex Hunter (Fully Self-Contained with Internal Geometry)
"""

from collections import deque
from vibe_sdk import Bot, Action, DIRECTION_DELTAS

    
class MyBot(Bot):
    # ==========================================
    # CLASS CONFIGURATION (SDK Contract)
    # ==========================================
    ABILITY = "SHIELD"
    ROLE = "HUNTER"

    def __init__(self, bot_id=None, **kwargs):
        super().__init__(bot_id=bot_id, **kwargs)
        self.home_base = None

    # ==========================================
    # 1. THE SHOP PHASE (buy)
    # ==========================================
    def buy(self, shop):
        """
        Called once before every map.
        Prioritizes ARMOR (+15 HP) to prevent feeding bounties,
        and KIT_RAILGUN for instant 25-damage line burst.
        """
        credits = shop.get("credits", 4)
        items = []

        if credits >= 5:
            items = ["ARMOR", "KIT_RAILGUN"]
        elif credits == 4:
            items = ["ARMOR", "SCOPE"]
        elif credits == 3:
            items = ["KIT_RAILGUN"]
        elif credits >= 2:
            items = ["ARMOR"]

        return {
            "role": "HUNTER",
            "items": items
        }

    # ==========================================
    # 2. INTERNAL GEOMETRY & ALGORITHMS
    # ==========================================
    def dist(self, p1, p2):
        """Chebyshev distance (max(|dx|, |dy|))."""
        return max(abs(p1[0] - p2[0]), abs(p1[1] - p2[1]))

    def get_dir(self, start, target):
        """Converts coordinate delta into SDK direction string."""
        delta = (target[0] - start[0], target[1] - start[1])
        for name, d in DIRECTION_DELTAS.items():
            if d == delta:
                return name
        return "EAST"

    def compute_shot_path(self, start, direction_name, max_range, walls):
        """
        Calculates line-of-fire tiles up to max_range.
        Correctly stops at walls and enforces the 'squeeze rule'.
        """
        dx, dy = DIRECTION_DELTAS[direction_name]
        cx, cy = start
        path = []

        for _ in range(max_range):
            nx, ny = cx + dx, cy + dy

            # Check board bounds (12x12)
            if not (0 <= nx < 12 and 0 <= ny < 12):
                break

            # Blocked by a direct wall
            if (nx, ny) in walls:
                break

            # Squeeze rule: diagonal cannot pass between touching wall corners
            if abs(dx) == 1 and abs(dy) == 1:
                if (cx + dx, cy) in walls and (cx, cy + dy) in walls:
                    break

            path.append((nx, ny))
            cx, cy = nx, ny

        return path

    def get_hazard_tiles(self, view):
        """Returns set of tiles currently threatened by bombs, airstrikes, or orbitals."""
        hazards = set()
        for b in view.get("visible_bombs", []):
            det = b.get("turns_until_detonation", 3)
            # Dangerous if exploding in 1 or 2 turns
            if det <= 2:
                rad = b.get("blast_radius", 1)
                bx, by = b["x"], b["y"]
                for dx in range(-rad, rad + 1):
                    for dy in range(-rad, rad + 1):
                        hazards.add((bx + dx, by + dy))
        return hazards

    def bfs_next_step(self, start, target, walls, hazards, occupied_tiles):
        """
        Fast Breadth-First Search on a 12x12 grid.
        Returns the next coordinate toward target avoiding walls, hazards, and bots.
        """
        if start == target:
            return start

        blocked = set(walls)
        if start not in hazards:
            blocked.update(hazards)
        blocked.update(occupied_tiles)

        queue = deque([[start]])
        visited = {start}

        while queue:
            path = queue.popleft()
            curr = path[-1]

            if curr == target:
                return path[1] if len(path) > 1 else start

            for dx, dy in DIRECTION_DELTAS.values():
                nxt = (curr[0] + dx, curr[1] + dy)
                if 0 <= nxt[0] < 12 and 0 <= nxt[1] < 12:
                    # Enforce squeeze rule for movement
                    if abs(dx) == 1 and abs(dy) == 1:
                        if (curr[0] + dx, curr[1]) in walls and (curr[0], curr[1] + dy) in walls:
                            continue

                    if nxt not in blocked and nxt not in visited:
                        visited.add(nxt)
                        queue.append(path + [nxt])

        # Fallback without bot obstacles if path is heavily crowded
        if blocked != set(walls):
            queue = deque([[start]])
            visited = {start}
            while queue:
                path = queue.popleft()
                curr = path[-1]
                if curr == target:
                    return path[1] if len(path) > 1 else start
                for dx, dy in DIRECTION_DELTAS.values():
                    nxt = (curr[0] + dx, curr[1] + dy)
                    if 0 <= nxt[0] < 12 and 0 <= nxt[1] < 12:
                        if abs(dx) == 1 and abs(dy) == 1:
                            if (curr[0] + dx, curr[1]) in walls and (curr[0], curr[1] + dy) in walls:
                                continue
                        if nxt not in walls and nxt not in visited:
                            visited.add(nxt)
                            queue.append(path + [nxt])

        return start

    # ==========================================
    # 3. DECISION ENGINE (decide)
    # ==========================================
    def decide(self, view):
        me = view["self"]
        my_pos = (me["x"], me["y"])
        energy = me["energy"]
        hp = me["hp"]
        ability_ready = me.get("ability_ready", False)
        held_item = me.get("item")

        walls = set(tuple(w) for w in view.get("walls", []))
        hazards = self.get_hazard_tiles(view)

        # Cache starting corner
        if self.home_base is None:
            base_data = me.get("base", [0, 0])
            self.home_base = (base_data["x"], base_data["y"]) if isinstance(base_data, dict) else tuple(base_data)

        enemies = view.get("visible_enemies", [])
        occupied = {(e["x"], e["y"]) for e in enemies}

        events = view.get("active_events", [])
        is_blood_moon = "BLOOD_MOON" in events
        turn = view.get("turn", 0)
        overtime_turn = view.get("overtime_turn", 32)
        is_overtime = "OVERTIME" in events or turn >= overtime_turn

        lethal_melee = 32 if is_blood_moon else 22

        # ------------------------------------------------------------------
        # TIER 1: EMERGENCY SURVIVAL (Protect Streak & Avoid +25 Bounty)
        # ------------------------------------------------------------------
        if my_pos in hazards:
            for name, delta in DIRECTION_DELTAS.items():
                cand = (my_pos[0] + delta[0], my_pos[1] + delta[1])
                if 0 <= cand[0] < 12 and 0 <= cand[1] < 12:
                    if cand not in walls and cand not in hazards and cand not in occupied:
                        if energy >= 1:
                            return Action.move(name)
            if ability_ready and energy >= 10:
                return Action.ability()
            elif energy >= 2:
                return Action.defend()

        adjacent_enemies = [e for e in enemies if self.dist(my_pos, (e["x"], e["y"])) == 1 and not e.get("protected", False)]
        if hp <= 24 and adjacent_enemies:
            if ability_ready and energy >= 10:
                return Action.ability()
            elif energy >= 2:
                return Action.defend()

        if held_item == "MEDPACK" and hp <= 30 and energy >= 4:
            return Action.use_item()

        # ------------------------------------------------------------------
        # TIER 2: GUARANTEED EXECUTION (Melee Adjacent Finisher)
        # ------------------------------------------------------------------
        if adjacent_enemies and energy >= 5:
            killable = [e for e in adjacent_enemies if e["hp"] <= lethal_melee]
            if killable:
                target = min(killable, key=lambda x: x["hp"])
                return Action.attack(target["id"])
            if hp >= 35:
                target = min(adjacent_enemies, key=lambda x: x["hp"])
                return Action.attack(target["id"])

        # ------------------------------------------------------------------
        # TIER 3: RAILGUN SNIPER BURST (Using Internal Raycast)
        # ------------------------------------------------------------------
        if held_item == "RAILGUN" and energy >= 4:
            for name in DIRECTION_DELTAS.keys():
                path = self.compute_shot_path(my_pos, name, 12, walls)
                for tx, ty in path:
                    for e in enemies:
                        if (e["x"], e["y"]) == (tx, ty) and not e.get("protected", False):
                            return Action.use_item(direction=name)

        # ------------------------------------------------------------------
        # TIER 4: KILL CONFIRMED & TAG SCAVENGING (+15 Points)
        # ------------------------------------------------------------------
        tags = view.get("tags", [])
        if tags and energy >= 1:
            nearby_tags = [t for t in tags if self.dist(my_pos, (t["x"], t["y"])) <= 3]
            if nearby_tags:
                closest_tag = min(nearby_tags, key=lambda t: self.dist(my_pos, (t["x"], t["y"])))
                next_step = self.bfs_next_step(my_pos, (closest_tag["x"], closest_tag["y"]), walls, hazards, occupied)
                if next_step != my_pos:
                    return Action.move(self.get_dir(my_pos, next_step))

        # ------------------------------------------------------------------
        # TIER 5: RANGED EXECUTION (SHOOT)
        # ------------------------------------------------------------------
        if energy >= 6:
            lethal_shot = 18 if is_blood_moon else 12
            for name in DIRECTION_DELTAS.keys():
                path = self.compute_shot_path(my_pos, name, 4, walls)
                for tx, ty in path:
                    for e in enemies:
                        if (e["x"], e["y"]) == (tx, ty) and not e.get("protected", False):
                            if e["hp"] <= lethal_shot:
                                return Action.shoot(name)

        # ------------------------------------------------------------------
        # TIER 6: HIGH-VALUE TARGET STALKING (The Bounty Board)
        # ------------------------------------------------------------------
        valid_targets = [e for e in enemies if not e.get("protected", False)]
        if valid_targets and energy >= 1:
            def bounty_score(e):
                score = 0
                reasons = e.get("mark_reasons", [])
                if "CROWN" in reasons or e.get("crowned", False): score += 50
                if "CORE" in reasons or e.get("carrying_core", False): score += 40
                if e["hp"] <= 30: score += 35
                if "LOUD" in reasons: score += 20
                if "CARGO" in reasons: score += 15
                score -= self.dist(my_pos, (e["x"], e["y"])) * 3
                return score

            best_target = max(valid_targets, key=bounty_score)
            next_step = self.bfs_next_step(my_pos, (best_target["x"], best_target["y"]), walls, hazards, occupied)
            if next_step != my_pos:
                return Action.move(self.get_dir(my_pos, next_step))

        # ------------------------------------------------------------------
        # TIER 7: OBJECTIVES, CRATES & SPILLED LOOT
        # ------------------------------------------------------------------
        crates = view.get("crates", [])
        for c in crates:
            if (c["x"], c["y"]) == my_pos and energy >= 2:
                return Action.collect(c["id"])

        core = view.get("visible_core")
        if core and core.get("status") == "GROUND" and (core.get("x"), core.get("y")) == my_pos and energy >= 2:
            return Action.collect("CORE")

        if crates and energy >= 1 and held_item is None:
            closest_crate = min(crates, key=lambda c: self.dist(my_pos, (c["x"], c["y"])))
            next_step = self.bfs_next_step(my_pos, (closest_crate["x"], closest_crate["y"]), walls, hazards, occupied)
            if next_step != my_pos:
                return Action.move(self.get_dir(my_pos, next_step))

        # ------------------------------------------------------------------
        # TIER 8: OVERTIME / BANKING FALLBACK
        # ------------------------------------------------------------------
        if me.get("cargo_units", 0) >= 2 or (is_overtime and me.get("cargo_units", 0) > 0):
            if my_pos != self.home_base and energy >= 1:
                next_step = self.bfs_next_step(my_pos, self.home_base, walls, hazards, occupied)
                if next_step != my_pos:
                    return Action.move(self.get_dir(my_pos, next_step))

        # ------------------------------------------------------------------
        # TIER 9: CENTRAL AMBUSH (Fallback)
        # ------------------------------------------------------------------
        center = (5, 5)
        next_step = self.bfs_next_step(my_pos, center, walls, hazards, occupied)
        if next_step != my_pos and energy >= 1:
            return Action.move(self.get_dir(my_pos, next_step))

        return Action.defend() if energy >= 2 else Action.move("EAST")