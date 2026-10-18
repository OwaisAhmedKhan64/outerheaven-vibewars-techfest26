"""
my_bot.py - Vibe Wars Tournament Bot
Strategy: Tactical Hunter (Objective Priority + Prudent Bounty Hunter)
"""

from collections import deque
from vibe_sdk import Bot, Action, DIRECTION_DELTAS


class MyBot(Bot):
    ABILITY = "SHIELD"
    ROLE = "HUNTER"

    def __init__(self, bot_id=None, **kwargs):
        super().__init__(bot_id=bot_id, **kwargs)
        self.home_base = None

    def buy(self, shop):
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
        return {"role": "HUNTER", "items": items}

    def dist(self, p1, p2):
        return max(abs(p1[0] - p2[0]), abs(p1[1] - p2[1]))

    def get_dir(self, start, target):
        delta = (target[0] - start[0], target[1] - start[1])
        for name, d in DIRECTION_DELTAS.items():
            if d == delta:
                return name
        return "EAST"

    def compute_shot_path(self, start, direction_name, max_range, walls):
        dx, dy = DIRECTION_DELTAS[direction_name]
        cx, cy = start
        path = []
        for _ in range(max_range):
            nx, ny = cx + dx, cy + dy
            if not (0 <= nx < 12 and 0 <= ny < 12):
                break
            if (nx, ny) in walls:
                break
            if abs(dx) == 1 and abs(dy) == 1:
                if (cx + dx, cy) in walls and (cx, cy + dy) in walls:
                    break
            path.append((nx, ny))
            cx, cy = nx, ny
        return path

    def get_hazard_tiles(self, view):
        hazards = set()
        for b in view.get("visible_bombs", []):
            det = b.get("turns_until_detonation", 3)
            if det <= 2:
                rad = b.get("blast_radius", 1)
                bx, by = b["x"], b["y"]
                for dx in range(-rad, rad + 1):
                    for dy in range(-rad, rad + 1):
                        hazards.add((bx + dx, by + dy))
        return hazards

    def bfs_next_step(self, start, target, walls, hazards, occupied_tiles):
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
                    if abs(dx) == 1 and abs(dy) == 1:
                        if (curr[0] + dx, curr[1]) in walls and (curr[0], curr[1] + dy) in walls:
                            continue
                    if nxt not in blocked and nxt not in visited:
                        visited.add(nxt)
                        queue.append(path + [nxt])

        # Fallback ignoring occupied tiles if blocked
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

    def decide(self, view):
        me = view["self"]
        my_pos = (me["x"], me["y"])
        energy = me["energy"]
        hp = me["hp"]
        ability_ready = me.get("ability_ready", False)
        held_item = me.get("item")

        walls = set(tuple(w) for w in view.get("walls", []))
        hazards = self.get_hazard_tiles(view)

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
        # 1. EMERGENCY SURVIVAL (Dodge Bombs / Critical Health Shield)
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
        if hp <= 25 and adjacent_enemies:
            if ability_ready and energy >= 10:
                return Action.ability()
            elif energy >= 2:
                return Action.defend()

        if held_item == "MEDPACK" and hp <= 35 and energy >= 4:
            return Action.use_item()

        # ------------------------------------------------------------------
        # 2. FINISHER: ADJACENT MELEE ATTACK
        # ------------------------------------------------------------------
        if adjacent_enemies and energy >= 5:
            killable = [e for e in adjacent_enemies if e["hp"] <= lethal_melee]
            if killable:
                target = min(killable, key=lambda x: x["hp"])
                return Action.attack(target["id"])
            if hp >= 40:
                target = min(adjacent_enemies, key=lambda x: x["hp"])
                return Action.attack(target["id"])
            else:
                # If we are low HP and enemy is healthy, retreat/defend rather than trading!
                return Action.defend() if energy >= 2 else Action.move("EAST")

        # ------------------------------------------------------------------
        # 3. RAILGUN BURST (Ranged Line Execution)
        # ------------------------------------------------------------------
        if held_item == "RAILGUN" and energy >= 4:
            for name in DIRECTION_DELTAS.keys():
                path = self.compute_shot_path(my_pos, name, 12, walls)
                for tx, ty in path:
                    for e in enemies:
                        if (e["x"], e["y"]) == (tx, ty) and not e.get("protected", False):
                            return Action.use_item(direction=name)

        # ------------------------------------------------------------------
        # 4. CORE OBJECTIVE PRIORITY (+60 PTS)
        # ------------------------------------------------------------------
        core = view.get("visible_core")
        if core:
            # A. If we are carrying Core: SPRINT TO NEAREST UPLINK PAD
            if me.get("carrying_core", False):
                pads = view.get("uplink_pads", [])
                if pads:
                    closest_pad = min(pads, key=lambda p: self.dist(my_pos, tuple(p)))
                    next_step = self.bfs_next_step(my_pos, tuple(closest_pad), walls, hazards, occupied)
                    if next_step != my_pos and energy >= 1:
                        return Action.move(self.get_dir(my_pos, next_step))

            # B. If Core is on Ground: SPRINT TO CORE AND COLLECT
            if core.get("status") == "GROUND":
                core_pos = (core["x"], core["y"])
                if my_pos == core_pos and energy >= 2:
                    return Action.collect("CORE")
                elif energy >= 1:
                    next_step = self.bfs_next_step(my_pos, core_pos, walls, hazards, occupied)
                    if next_step != my_pos:
                        return Action.move(self.get_dir(my_pos, next_step))

        # ------------------------------------------------------------------
        # 5. KILL CONFIRMED & TAG SCAVENGING (+15 PTS)
        # ------------------------------------------------------------------
        tags = view.get("tags", [])
        if tags and energy >= 1:
            nearby_tags = [t for t in tags if self.dist(my_pos, (t["x"], t["y"])) <= 4]
            if nearby_tags:
                closest_tag = min(nearby_tags, key=lambda t: self.dist(my_pos, (t["x"], t["y"])))
                next_step = self.bfs_next_step(my_pos, (closest_tag["x"], closest_tag["y"]), walls, hazards, occupied)
                if next_step != my_pos:
                    return Action.move(self.get_dir(my_pos, next_step))

        # ------------------------------------------------------------------
        # 6. RANGED SNIPE (SHOOT)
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
        # 7. CARGO BANKING AT BASE (Sprint to Base in Overtime!)
        # ------------------------------------------------------------------
        cargo = me.get("cargo_units", 0)
        # IN OVERTIME (Turn >= 32): BANK IMMEDIATELY! Do not hoard! [p. 9, 11]
        if is_overtime and cargo > 0:
            if my_pos != self.home_base and energy >= 1:
                next_step = self.bfs_next_step(my_pos, self.home_base, walls, hazards, occupied)
                if next_step != my_pos:
                    return Action.move(self.get_dir(my_pos, next_step))

        # Normal turns: bank if carrying 3+ units [p. 11, 15]
        if cargo >= 3:
            if my_pos != self.home_base and energy >= 1:
                next_step = self.bfs_next_step(my_pos, self.home_base, walls, hazards, occupied)
                if next_step != my_pos:
                    return Action.move(self.get_dir(my_pos, next_step))

        # ------------------------------------------------------------------
        # 8. RESOURCE & CRATE HARVESTING (Stop picking up after Turn 34!)
        # ------------------------------------------------------------------
        # Collect crate or resource if standing on it [p. 7]
        crates = view.get("crates", [])
        for c in crates:
            if (c["x"], c["y"]) == my_pos and energy >= 2:
                return Action.collect(c["id"])

        resources = view.get("visible_resources", [])
        for r in resources:
            if (r["x"], r["y"]) == my_pos and energy >= 2 and cargo < me.get("cargo_capacity", 4):
                return Action.collect(r["id"])

        # Pathfind to resources ONLY if before Turn 34 (don't get caught with cargo at match end) [p. 4, 11]
        if (crates or resources) and energy >= 1 and turn < 34:
            targets = []
            if held_item is None:
                targets.extend([(c["x"], c["y"]) for c in crates])
            if cargo < me.get("cargo_capacity", 4):
                targets.extend([(r["x"], r["y"]) for r in resources])

            if targets:
                closest_obj = min(targets, key=lambda p: self.dist(my_pos, p))
                next_step = self.bfs_next_step(my_pos, closest_obj, walls, hazards, occupied)
                if next_step != my_pos:
                    return Action.move(self.get_dir(my_pos, next_step))
                
        # ------------------------------------------------------------------
        # 9. TARGET STALKING (Only Hunt Weak or High-Bounty Enemies)
        # ------------------------------------------------------------------
        valid_targets = [e for e in enemies if not e.get("protected", False)]
        if valid_targets and energy >= 1:
            # Filter targets: only chase if we have more HP than them, or they are low HP <= 30
            huntable = [e for e in valid_targets if hp >= e["hp"] or e["hp"] <= 30]
            if huntable:
                best_target = min(huntable, key=lambda e: self.dist(my_pos, (e["x"], e["y"])))
                next_step = self.bfs_next_step(my_pos, (best_target["x"], best_target["y"]), walls, hazards, occupied)
                if next_step != my_pos:
                    return Action.move(self.get_dir(my_pos, next_step))

        # ------------------------------------------------------------------
        # 10. CENTRAL FALLBACK PATROL
        # ------------------------------------------------------------------
        center = (5, 5)
        next_step = self.bfs_next_step(my_pos, center, walls, hazards, occupied)
        if next_step != my_pos and energy >= 1:
            return Action.move(self.get_dir(my_pos, next_step))

        return Action.defend() if energy >= 2 else Action.move("EAST")