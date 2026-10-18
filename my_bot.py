"""Your bot. This is the only file you have to edit and the only file you submit.

What's here is a legal, complete bot: it runs a full match without crashing
and never makes an illegal action. It is only a starting point, not a plan:
it walks toward the first resource it sees, picks it up, and otherwise walks
to the middle.

Run `python check.py` to make sure your bot is valid.
Run `python play.py` to watch it play a match.
Every rule is in docs/RULES.md; every action and view field is in
docs/BOT_SDK_CONTRACT.md.
"""
from vibe_sdk import DIRECTION_DELTAS, Action, Bot


class MyBot(Bot):
    # One of: "DASH", "SHIELD", "BLINK", "BOMB", "SHOVE", or None.
    # Fixed for the whole match -- you pick it here, not per turn.
    ABILITY = None

    # One of: "HUNTER", "HAULER", "RUNNER", "WARDEN", or None. Rivals never
    # see it. buy() below may switch role per map.
    ROLE = None

    def buy(self, shop):
        """Called once before every map. Spend credits on upgrades.

        shop = {"credits": 4, "prices": {...}, "roles": [...], "map": 1,
                "your_placements": [...], "credit_cap": 10}
        Unspent credits carry to the next map. Anything invalid buys nothing.
        """
        return {"role": self.ROLE, "items": []}

    def decide(self, view):
        me = view["self"]
        hold_full = me["cargo_units"] >= me["cargo_capacity"]

        # Standing on a resource with room in the hold: pick it up.
        if not hold_full:
            for resource in view["visible_resources"]:
                if (resource["x"], resource["y"]) == (me["x"], me["y"]):
                    return Action.collect(resource["id"])

            # A resource in sight: walk toward it.
            if view["visible_resources"]:
                target = view["visible_resources"][0]
                return Action.move(self.step_toward(me, target["x"], target["y"]))

        # Otherwise walk toward the middle of the board.
        board = view["board"]
        return Action.move(self.step_toward(me, board["width"] // 2, board["height"] // 2))

    def step_toward(self, me, target_x, target_y):
        """One step toward a target, diagonals allowed. Ignores walls and bots."""
        dx = (target_x > me["x"]) - (target_x < me["x"])
        dy = (target_y > me["y"]) - (target_y < me["y"])
        if (dx, dy) == (0, 0):
            dx = 1 if me["x"] == 0 else -1
        for name, delta in DIRECTION_DELTAS.items():
            if delta == (dx, dy):
                return name
        return "EAST"
