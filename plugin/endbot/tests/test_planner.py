"""Pure expansion and checking of language-model-written chain plans."""

import unittest

from endbot_core.planner import PlanProblem, World, expand

LOGS = ["oak_log", "birch_log", "spruce_log"]
PLANKS = ["oak_planks", "birch_planks", "spruce_planks"]


def item(name: str, count: int) -> dict:
    return {"item": f"minecraft:{name}", "count": count}


def tag(name: str, count: int, items: list[str]) -> dict:
    return {"tag": f"minecraft:{name}", "count": count, "items": [f"minecraft:{item_}" for item_ in items], "more": 0}


def craft(makes: int, ingredients: list[dict], table: bool = False) -> dict:
    return {"makes": makes, "table": table, "ingredients": ingredients}


def smelt(block: str, source, makes: int = 1) -> dict:
    if isinstance(source, str):
        source = {"item": f"minecraft:{source}"}
    else:
        source = {key: value for key, value in source.items() if key != "count"}
    return {"block": f"minecraft:{block}", "input": source, "makes": makes}


def recipes_with(overrides: dict[str, dict] | None = None):
    overrides = overrides or {}

    def recipes(name: str) -> dict:
        if name in overrides:
            return {"item": f"minecraft:{name}", **overrides[name]}
        data = {
            "stick": {"crafting": [craft(4, [tag("planks", 2, PLANKS)])], "smelting": []},
            "crafting_table": {"crafting": [craft(1, [tag("planks", 4, PLANKS)])], "smelting": []},
            "torch": {"crafting": [craft(4, [item("coal", 1), item("stick", 1)])], "smelting": []},
            "iron_pickaxe": {
                "crafting": [craft(1, [item("iron_ingot", 3), item("stick", 2)], table=True)],
                "smelting": [],
            },
            "wooden_pickaxe": {
                "crafting": [craft(1, [tag("planks", 3, PLANKS), item("stick", 2)], table=True)],
                "smelting": [],
            },
            "stone_pickaxe": {
                "crafting": [craft(1, [tag("stone_tool_materials", 3, ["cobblestone"]), item("stick", 2)], table=True)],
                "smelting": [],
            },
            "iron_ingot": {
                "crafting": [craft(9, [item("iron_block", 1)])],
                "smelting": [smelt("furnace", "raw_iron"), smelt("blast_furnace", "raw_iron")],
            },
            "iron_block": {"crafting": [craft(1, [item("iron_ingot", 9)], table=True)], "smelting": []},
            "cooked_chicken": {
                "crafting": [],
                "smelting": [smelt("furnace", "raw_chicken"), smelt("smoker", "raw_chicken")],
            },
            "glass": {"crafting": [], "smelting": [smelt("furnace", "sand")]},
            "charcoal": {"crafting": [], "smelting": [smelt("furnace", tag("logs_that_burn", 1, LOGS))]},
        }
        for wood in ("oak", "birch", "spruce"):
            data[f"{wood}_planks"] = {"crafting": [craft(4, [item(f"{wood}_log", 1)])], "smelting": []}
        answer = data.get(name, {"crafting": [], "smelting": []})
        return {"item": f"minecraft:{name}", **answer}

    return recipes


def recipes_with_twelve_woods():
    base = recipes_with()
    extra_woods = ("acacia", "jungle", "dark_oak", "mangrove", "cherry", "pale_oak", "bamboo", "crimson", "warped")
    planks = PLANKS + [f"{wood}_planks" for wood in extra_woods]
    log_names = {
        "bamboo": "bamboo_block",
        "crimson": "crimson_stem",
        "warped": "warped_stem",
    }

    def recipes(name: str) -> dict:
        if name == "stick":
            return {"item": f"minecraft:{name}", "crafting": [craft(4, [tag("planks", 2, planks)])], "smelting": []}
        if name == "wooden_pickaxe":
            return {
                "item": f"minecraft:{name}",
                "crafting": [craft(1, [tag("planks", 3, planks), item("stick", 2)], table=True)],
                "smelting": [],
            }
        for wood in extra_woods:
            if name == f"{wood}_planks":
                log = log_names.get(wood, f"{wood}_log")
                return {"item": f"minecraft:{name}", "crafting": [craft(4, [item(log, 1)])], "smelting": []}
        return base(name)

    return recipes


def experiment_world(**changes) -> World:
    values = {
        "inventory": {
            "wooden_pickaxe": 1,
            "stone_pickaxe": 1,
            "coal": 6,
            "raw_chicken": 3,
            "cobblestone": 12,
            "oak_planks": 2,
            "apple": 2,
        },
        "visible_blocks": frozenset({
            "grass_block", "dirt", "stone", "oak_log", "birch_log", "coal_ore", "iron_ore", "sand",
        }),
        "reachable": frozenset({"crafting_table", "furnace", "chest"}),
        "entities": frozenset({"cow", "chicken", "zombie"}),
    }
    values.update(changes)
    return World(**values)


def problem(steps, world, recipes) -> str:
    try:
        expand(steps, world, recipes)
    except PlanProblem as error:
        return str(error)
    raise AssertionError("expand did not raise PlanProblem")


class ReferenceExpansionTests(unittest.TestCase):
    def test_the_experiment_expansions(self):
        cases = (
            (
                ["make iron_pickaxe 1"],
                ["mine iron_ore 3", "smelt raw_iron 3 in furnace", "wait 30", "collect from furnace",
                 "craft stick 4", "craft iron_pickaxe 1"],
            ),
            (["make torch 4", "give torch 4"], ["craft stick 4", "craft torch 4", "give torch 4"]),
            (
                ["make cooked_chicken 3", "give cooked_chicken 3"],
                ["smelt raw_chicken 3 in furnace", "wait 30", "collect from furnace", "give cooked_chicken 3"],
            ),
            (
                ["make crafting_table 1"],
                ["mine oak_log 1", "craft oak_planks 4", "craft crafting_table 1"],
            ),
            (["make stone_pickaxe 1"], []),
            (["mine dirt until full", "give dirt all"], ["mine dirt until full", "give dirt all"]),
        )
        for steps, expected in cases:
            with self.subTest(steps=steps):
                self.assertEqual(expand(steps, experiment_world(), recipes_with()), expected)

    def test_the_experiment_rejections(self):
        message = problem(["smelt iron_ore 3"], experiment_world(), recipes_with())
        self.assertIn('step 1 "smelt iron_ore 3"', message)
        self.assertIn("iron_ore is not a smelting input", message)
        message = problem(["walk forward forever", "come"], experiment_world(), recipes_with())
        self.assertIn("walk forever never ends, so it must be the last step", message)
        message = problem(["give diamond 10"], experiment_world(), recipes_with())
        self.assertEqual(message, 'step 1 "give diamond 10": the Bot would have 0 diamond at that point')


STATION_RECIPES = {
    "chest": {"crafting": [craft(1, [tag("planks", 8, PLANKS)], table=True)], "smelting": []},
    "furnace": {"crafting": [craft(1, [tag("stone_materials", 8, ["cobblestone"])], table=True)], "smelting": []},
}


class PlaceTests(unittest.TestCase):
    def test_a_placed_chest_can_be_used_by_the_steps_after_it(self):
        world = experiment_world(reachable=frozenset(), inventory={"minecraft:chest": 1, "dirt": 5})
        self.assertEqual(expand(["置いて minecraft:chest", "put everything into chest"], world, recipes_with()),
                         ["place chest", "put everything into chest"])
        self.assertIn("no chest is visible nearby",
                      problem(["put dirt all", "place chest"], world, recipes_with()))
        self.assertIn("no barrel is visible nearby",
                      problem(["place chest", "put dirt all into barrel"], world, recipes_with()))

    def test_place_uses_up_the_block_and_takes_only_the_four_stations(self):
        world = experiment_world(reachable=frozenset(), inventory={"chest": 1, "dirt": 5})
        self.assertIn("the Bot would have 0 chest", problem(["place chest", "place chest"], world, recipes_with()))
        for text in ("place dirt", "place", "place chest 1"):
            self.assertIn("place <crafting_table|furnace|chest|barrel>", problem([text], world, recipes_with()))

    def test_a_placed_container_holds_only_what_the_plan_put_in(self):
        world = experiment_world(reachable=frozenset(), inventory={"chest": 2, "apple": 1, "dirt": 5})
        for steps in (["place chest", "take apple 1"], ["place chest", "take apple all"],
                      ["place chest", "put apple 1", "take apple 2"],
                      ["place chest", "put apple 1", "take apple 1", "take apple 1"],
                      ["place chest", "put dirt all", "take dirt 6"]):
            with self.subTest(steps=steps):
                self.assertIn("the placed chest would hold", problem(steps, world, recipes_with()))
        for steps in (["place chest", "put apple 1", "take apple 1", "give apple 1"],
                      ["place chest", "put everything", "take dirt 5", "give dirt 5"],
                      ["place chest", "put dirt all", "place chest", "take dirt all"]):
            with self.subTest(steps=steps):
                self.assertEqual(expand(steps, world, recipes_with()), steps)
        there = experiment_world(reachable=frozenset({"chest"}), inventory={"chest": 1})
        self.assertEqual(expand(["place chest", "take apple 2"], there, recipes_with()),
                         ["place chest", "take apple 2"])

    def test_a_placed_station_can_be_mined_back_and_is_then_gone(self):
        world = experiment_world(reachable=frozenset(), inventory={"oak_planks": 16, "crafting_table": 1})
        recipes = recipes_with(STATION_RECIPES)
        self.assertEqual(
            expand(["place crafting_table", "make chest", "mine crafting_table", "give crafting_table"],
                   world, recipes),
            ["place crafting_table", "craft chest 1", "mine crafting_table", "give crafting_table"])
        self.assertIn("needs a crafting table", problem(
            ["place crafting_table", "mine crafting_table", "craft chest 1"], world, recipes))
        self.assertIn("only 1 crafting_table", problem(
            ["place crafting_table", "mine crafting_table 2"], world, recipes))
        self.assertIn("crafting_table is not visible nearby", problem(["mine crafting_table"], world, recipes))

    def test_what_mining_a_placed_block_leaves_unknown_is_not_counted_on(self):
        world = experiment_world(reachable=frozenset(), visible_blocks=frozenset(), inventory={
            "crafting_table": 1, "chest": 2, "apple": 2, "furnace": 1, "sand": 1, "coal": 1, "wooden_pickaxe": 1})
        recipes = recipes_with(STATION_RECIPES)
        # At night `until night` mines nothing.
        self.assertIn("needs a count", problem(
            ["place crafting_table", "mine crafting_table until night", "give crafting_table 1"], world, recipes))
        # A furnace that still burns is a lit_furnace.
        self.assertIn("may still be burning", problem(
            ["place furnace", "smelt sand 1 in furnace", "wait 11", "collect from furnace", "mine furnace"],
            world, recipes))
        unused = ["place furnace", "mine furnace", "give furnace 1"]
        self.assertEqual(expand(unused, world, recipes), unused)
        # The chest that was mined may be the one with the apples.
        self.assertIn("would hold 0 apple", problem(
            ["place chest", "put apple 2", "place chest", "mine chest", "take apple 2"], world, recipes))
        again = ["place chest", "place chest", "mine chest", "put apple 2", "take apple 2"]
        self.assertEqual(expand(again, world, recipes), again)

    def test_make_places_a_table_only_when_none_is_there(self):
        world = experiment_world(reachable=frozenset(), inventory={"oak_planks": 12})
        recipes = recipes_with(STATION_RECIPES)
        self.assertEqual(
            expand(["make chest 1", "place chest"], world, recipes),
            ["craft crafting_table 1", "place crafting_table", "craft chest 1", "place chest"])
        carried = experiment_world(reachable=frozenset(), inventory={"oak_planks": 8, "crafting_table": 1})
        self.assertEqual(expand(["make chest 1"], carried, recipes), ["place crafting_table", "craft chest 1"])
        there = experiment_world(reachable=frozenset({"crafting_table"}), inventory={"oak_planks": 8})
        self.assertEqual(expand(["make chest 1"], there, recipes), ["craft chest 1"])
        self.assertEqual(expand(["make stick 4"], carried, recipes), ["craft stick 4"])

    def test_make_places_a_table_and_a_furnace_when_it_needs_both(self):
        world = experiment_world(
            reachable=frozenset(), inventory={"oak_planks": 4, "cobblestone": 8, "sand": 1, "coal": 1})
        self.assertEqual(
            expand(["make glass 1"], world, recipes_with(STATION_RECIPES)),
            ["craft crafting_table 1", "place crafting_table", "craft furnace 1", "place furnace",
             "smelt sand 1 in furnace", "wait 10", "collect from furnace"])

    def test_a_make_that_no_station_helps_keeps_its_first_reason(self):
        world = experiment_world(reachable=frozenset(), inventory={}, visible_blocks=frozenset({"oak_log"}))
        self.assertEqual(problem(["make diamond 1"], world, recipes_with()),
                         'step 1 "make diamond 1": no way to get diamond')


class ChoiceTests(unittest.TestCase):
    def test_a_tag_prefers_an_item_already_held_even_when_a_visible_log_could_make_another(self):
        world = experiment_world(inventory={"birch_planks": 2, "coal": 1})
        self.assertEqual(expand(["make stick 4"], world, recipes_with()), ["craft stick 4"])

    def test_a_tag_then_prefers_an_item_that_can_be_made_from_a_visible_log(self):
        world = experiment_world(inventory={"coal": 1}, visible_blocks=frozenset({"oak_log", "birch_log"}))
        self.assertEqual(
            expand(["make stick 4"], world, recipes_with()),
            ["mine oak_log 1", "craft oak_planks 4", "craft stick 4"],
        )

    def test_among_several_recipes_the_one_needing_fewer_new_steps_wins(self):
        torch = {
            "crafting": [
                craft(4, [item("charcoal", 1), item("stick", 1)]),
                craft(4, [item("coal", 1), item("stick", 1)]),
            ],
            "smelting": [],
        }
        recipes = recipes_with({"torch": torch})
        self.assertEqual(
            expand(["make torch 4"], experiment_world(), recipes),
            ["craft stick 4", "craft torch 4"],
        )

    def test_a_reachable_blast_furnace_is_preferred_for_being_twice_as_fast(self):
        world = experiment_world(reachable=frozenset({"crafting_table", "furnace", "blast_furnace", "chest"}))
        plan = expand(["make iron_ingot 1"], world, recipes_with())
        self.assertEqual(
            plan,
            ["mine iron_ore 1", "smelt raw_iron 1 in blast_furnace", "wait 5", "collect from blast_furnace"],
        )

    def test_recipes_are_asked_at_most_once_per_item(self):
        calls = []

        def counting(name: str) -> dict:
            calls.append(name)
            return recipes_with()(name)

        expand(["make iron_pickaxe 1"], experiment_world(), counting)
        self.assertEqual(len(calls), len(set(calls)))
        self.assertTrue(all(name == name.lower() and ":" not in name for name in calls))


class ExpansionFailureTests(unittest.TestCase):
    def test_cycles_are_rejected_instead_of_recurring_forever(self):
        overrides = {
            "iron_ingot": {"crafting": [craft(9, [item("iron_block", 1)])], "smelting": []},
            "iron_block": {"crafting": [craft(1, [item("iron_ingot", 9)])], "smelting": []},
        }
        message = problem(["make iron_ingot 1"], experiment_world(inventory={}), recipes_with(overrides))
        self.assertIn("depends on itself", message)

    def test_the_recipe_depth_is_capped(self):
        def recipes(name: str) -> dict:
            if name.startswith("a") and name[1:].isdigit() and int(name[1:]) < 20:
                following = item(f"a{int(name[1:]) + 1}", 1)
                return {"crafting": [craft(1, [following])], "smelting": []}
            return {"crafting": [], "smelting": []}

        message = problem(["make a0"], experiment_world(inventory={}), recipes)
        self.assertIn("recipe chain", message)
        self.assertIn("too deep", message)

    def test_a_missing_harvest_tool_makes_the_cheapest_pickaxe_before_mining(self):
        world = experiment_world(
            inventory={},
            visible_blocks=frozenset({"oak_log", "stone"}),
            reachable=frozenset({"crafting_table", "furnace"}),
        )
        plan = expand(["make cobblestone 1"], world, recipes_with())
        self.assertIn("craft wooden_pickaxe 1", plan)
        self.assertLess(plan.index("craft wooden_pickaxe 1"), plan.index("mine stone 1"))
        self.assertEqual(plan[-2:], ["craft wooden_pickaxe 1", "mine stone 1"])

    def test_fuel_already_held_is_used_without_an_acquisition_step(self):
        world = experiment_world(inventory={"raw_chicken": 3, "oak_log": 2}, visible_blocks=frozenset())
        self.assertEqual(
            expand(["make cooked_chicken 3"], world, recipes_with()),
            ["smelt raw_chicken 3 in furnace", "wait 30", "collect from furnace"],
        )

    def test_coal_is_preferred_to_wood_when_both_are_already_held(self):
        world = experiment_world(inventory={"raw_chicken": 1, "coal": 8, "oak_log": 10}, visible_blocks=frozenset())
        steps = ["make cooked_chicken 1", "give coal 7", "give oak_log 10"]
        self.assertEqual(
            expand(steps, world, recipes_with()),
            ["smelt raw_chicken 1 in furnace", "wait 10", "collect from furnace", "give coal 7", "give oak_log 10"],
        )

    def test_fuel_types_cannot_be_combined_to_reach_enough_burn_time(self):
        world = experiment_world(
            inventory={"raw_chicken": 9, "coal": 1, "oak_planks": 5},
            visible_blocks=frozenset(),
        )
        message = problem(["make cooked_chicken 9"], world, recipes_with())
        self.assertIn("no way to get fuel", message)

    def test_the_smelting_input_itself_is_never_chosen_as_its_fuel(self):
        world = experiment_world(
            inventory={},
            visible_blocks=frozenset({"oak_log"}),
            reachable=frozenset({"furnace"}),
        )
        plan = expand(["make charcoal 1"], world, recipes_with())
        self.assertIn("craft oak_planks 4", plan)
        self.assertLess(plan.index("craft oak_planks 4"), plan.index("smelt oak_log 1 in furnace"))
        self.assertEqual([step for step in plan if step.startswith("mine oak_log ")], ["mine oak_log 2"])

    def test_an_expansion_over_sixteen_steps_is_rejected(self):
        message = problem(["jump"] * 17, experiment_world(), recipes_with())
        self.assertIn("17 steps", message)
        self.assertIn("limit of 16", message)


class BatchingTests(unittest.TestCase):
    def empty_stress_world(self) -> World:
        return experiment_world(
            inventory={},
            visible_blocks=frozenset({"oak_log", "birch_log", "spruce_log", "stone", "iron_ore", "coal_ore"}),
            reachable=frozenset({"crafting_table", "furnace"}),
        )

    def test_an_empty_inventory_tool_chain_gathers_each_need_before_producing_it(self):
        plan = expand(["make iron_pickaxe 1"], self.empty_stress_world(), recipes_with_twelve_woods())
        self.assertEqual(
            plan,
            ["mine oak_log 3", "craft oak_planks 12", "craft stick 8", "craft wooden_pickaxe 1",
             "mine stone 3", "craft stone_pickaxe 1", "mine iron_ore 3", "smelt raw_iron 3 in furnace",
             "wait 30", "collect from furnace", "craft iron_pickaxe 1"],
        )

    def test_two_makes_from_empty_fit_the_merged_step_budget(self):
        steps = ["make iron_pickaxe 2", "make torch 16"]
        plan = expand(steps, self.empty_stress_world(), recipes_with_twelve_woods())
        self.assertLessEqual(len(plan), 16)
        self.assertEqual(
            plan,
            ["mine oak_log 4", "craft oak_planks 16", "craft stick 12", "craft wooden_pickaxe 1",
             "mine stone 3", "craft stone_pickaxe 1", "mine iron_ore 6", "smelt raw_iron 6 in furnace",
             "wait 60", "collect from furnace", "craft iron_pickaxe 2", "mine coal_ore 4", "craft torch 16"],
        )

    def test_adjacent_identical_mine_craft_and_wait_steps_are_merged(self):
        world = experiment_world(inventory={})
        self.assertEqual(expand(["mine dirt 1", "mine dirt 2"], world, recipes_with()), ["mine dirt 3"])
        self.assertEqual(expand(["wait 10", "wait 20"], world, recipes_with()), ["wait 30"])
        self.assertEqual(expand(["wait 10"] * 17, world, recipes_with()), ["wait 170"])
        world = experiment_world(inventory={"oak_planks": 4}, visible_blocks=frozenset())
        self.assertEqual(expand(["craft stick 4", "craft stick 4"], world, recipes_with()), ["craft stick 8"])

    def test_merging_respects_chain_limits_and_never_crosses_an_intervening_use(self):
        world = experiment_world(inventory={})
        steps = ["mine dirt 700", "mine dirt 400"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)
        self.assertEqual(expand(["wait 600", "wait 1"], world, recipes_with()), ["wait 600", "wait 1"])
        steps = ["mine dirt 1", "drop dirt 1", "mine dirt 2"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)
        world = experiment_world(inventory={"oak_planks": 34}, visible_blocks=frozenset())
        steps = ["craft stick 60", "craft stick 8"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)

    def test_partial_craft_batches_are_not_merged_because_merging_would_change_the_output(self):
        world = experiment_world(inventory={"oak_planks": 4}, visible_blocks=frozenset())
        steps = ["craft stick 1", "craft stick 1"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)

    def test_gathering_does_not_cross_a_step_that_uses_the_item(self):
        world = experiment_world(inventory={"coal": 2}, visible_blocks=frozenset({"oak_log"}))
        steps = ["make torch 4", "give stick all", "make torch 8"]
        self.assertEqual(
            expand(steps, world, recipes_with()),
            ["mine oak_log 1", "craft oak_planks 4", "craft stick 4", "craft torch 4",
             "give stick all", "craft stick 4", "craft torch 4"],
        )


class ReviewRegressionTests(unittest.TestCase):
    def test_blocks_needing_silk_touch_or_shears_are_not_make_mining_sources(self):
        world = experiment_world(
            inventory={"sand": 1, "coal": 1},
            visible_blocks=frozenset({"glass"}),
            reachable=frozenset({"furnace"}),
        )
        self.assertEqual(
            expand(["make glass 1"], world, recipes_with()),
            ["smelt sand 1 in furnace", "wait 10", "collect from furnace"],
        )
        world = experiment_world(inventory={}, visible_blocks=frozenset({"glass"}))
        message = problem(["mine glass 3", "give glass 1"], world, recipes_with())
        self.assertIn("would have 0 glass", message)
        world = experiment_world(inventory={"shears": 1}, visible_blocks=frozenset({"vine"}))
        self.assertEqual(expand(["mine vine 2", "give vine 2"], world, recipes_with()), ["mine vine 2", "give vine 2"])

    def test_smelting_expansion_collects_each_furnace_batch_before_the_next(self):
        world = experiment_world(
            inventory={"sand": 65, "coal_block": 2},
            visible_blocks=frozenset(),
            reachable=frozenset({"furnace"}),
        )
        self.assertEqual(
            expand(["make glass 65", "give glass 65"], world, recipes_with()),
            ["smelt sand 64 in furnace", "wait 600", "wait 40", "collect from furnace",
             "smelt sand 1 in furnace", "wait 10", "collect from furnace", "give glass 65"],
        )

    def test_a_smelt_into_a_nonempty_furnace_input_is_a_plan_problem(self):
        world = experiment_world(
            inventory={"sand": 16, "raw_iron": 1, "coal": 3},
            visible_blocks=frozenset(),
            reachable=frozenset({"furnace"}),
        )
        for steps in (
            ["smelt sand 8 in furnace", "smelt raw_iron 1 in furnace", "wait 90", "collect from furnace"],
            ["smelt sand 8 in furnace", "smelt sand 8 in furnace", "wait 160", "collect from furnace"],
            ["smelt sand 8 in furnace", "wait 10", "smelt sand 8 in furnace", "wait 150", "collect from furnace"],
        ):
            message = problem(steps, world, recipes_with())
            self.assertIn("wait for the furnace input to finish and collect first", message)

    def test_tag_consumption_is_checked_against_the_worst_slot_order(self):
        world = experiment_world(inventory={"oak_planks": 3, "birch_planks": 2}, visible_blocks=frozenset())
        message = problem(["craft stick 4", "give birch_planks 2"], world, recipes_with())
        self.assertIn("would have 0 birch_planks", message)
        self.assertEqual(
            expand(["craft stick 4", "give oak_planks 1"], world, recipes_with()),
            ["craft stick 4", "give oak_planks 1"],
        )
        message = problem(["craft stick 4", "give oak_planks 2"], world, recipes_with())
        self.assertIn("would have 1 oak_planks", message)
        widget = {
            "crafting": [{"makes": 1, "table": False, "ingredients": [
                {"item": "minecraft:stick", "count": 1}, {"item": "minecraft:oak_planks", "count": 1},
            ]}],
            "smelting": [],
        }
        world = experiment_world(
            inventory={"oak_planks": 2, "birch_planks": 2},
            visible_blocks=frozenset({"oak_log"}),
            reachable=frozenset({"crafting_table"}),
        )
        self.assertEqual(
            expand(["make widget 1"], world, recipes_with({"widget": widget})),
            ["craft stick 4", "mine oak_log 1", "craft oak_planks 4", "craft widget 1"],
        )
        reversed_ingredients = list(reversed(widget["crafting"][0]["ingredients"]))
        reversed_widget = {
            "crafting": [{"makes": 1, "table": False, "ingredients": reversed_ingredients}],
            "smelting": [],
        }
        self.assertEqual(
            expand(["make widget 1"], world, recipes_with({"widget": reversed_widget})),
            ["craft stick 4", "mine oak_log 1", "craft oak_planks 4", "craft widget 1"],
        )

    def test_make_never_mines_a_placed_craftable_block(self):
        def recipes(name):
            if name == "furnace":
                return {"item": "minecraft:furnace", "smelting": [],
                        "crafting": [craft(1, [item("cobblestone", 8)], table=True)]}
            if name == "granite":
                return {"item": "minecraft:granite", "smelting": [], "crafting": [craft(1, [item("diorite", 1)])]}
            return recipes_with()(name)

        placed = frozenset({"furnace", "crafting_table", "chest", "stone", "oak_log", "granite"})
        world = experiment_world(inventory={"cobblestone": 3, "wooden_pickaxe": 1}, visible_blocks=placed)
        self.assertEqual(expand(["make furnace"], world, recipes), ["mine stone 5", "craft furnace 1"])
        world = experiment_world(inventory={"oak_log": 4}, visible_blocks=placed)
        self.assertEqual(expand(["make crafting_table"], world, recipes),
                         ["craft oak_planks 4", "craft crafting_table 1"])
        world = experiment_world(inventory={}, visible_blocks=frozenset({"crafting_table"}))
        self.assertIn("cannot make crafting_table", problem(["make crafting_table"], world, recipes))
        # Asking for the block by name still mines it, and a natural block may be mined to make it.
        self.assertEqual(expand(["mine crafting_table 1"], world, recipes), ["mine crafting_table 1"])
        world = experiment_world(inventory={"wooden_pickaxe": 1}, visible_blocks=placed)
        self.assertEqual(expand(["make granite"], world, recipes), ["mine granite 1"])

    def test_make_mines_a_natural_block_that_is_also_smelted(self):
        def recipes(name):
            if name == "smooth_basalt":
                return {"item": "minecraft:smooth_basalt", "crafting": [], "smelting": [smelt("furnace", "basalt")]}
            return recipes_with()(name)

        world = experiment_world(inventory={"stone_pickaxe": 1}, visible_blocks=frozenset({"smooth_basalt"}),
                                 reachable=frozenset())
        self.assertEqual(expand(["make smooth_basalt 1"], world, recipes), ["mine smooth_basalt 1"])

    def test_a_container_may_carry_its_namespace(self):
        world = experiment_world(reachable=frozenset({"chest", "barrel"}))
        self.assertEqual(expand(["put apple 1 into minecraft:chest"], world, recipes_with()),
                         ["put apple 1 into chest"])
        self.assertEqual(expand(["put everything into Minecraft:Barrel"], world, recipes_with()),
                         ["put everything into barrel"])
        self.assertEqual(expand(["take apple 1 from minecraft:barrel"], world, recipes_with()),
                         ["take apple 1 from barrel"])
        self.assertIn("chest|barrel", problem(["put apple 1 into minecraft:furnace"], world, recipes_with()))

    def test_chest_items_are_rendered_with_their_namespace_where_chain_requires_it(self):
        world = experiment_world(inventory={"chest": 2}, visible_blocks=frozenset())
        self.assertEqual(expand(["give minecraft:chest 1"], world, recipes_with()), ["give minecraft:chest 1"])
        self.assertEqual(expand(["drop minecraft:chest 1"], world, recipes_with()), ["drop minecraft:chest 1"])
        cooked_chest = {
            "crafting": [],
            "smelting": [{"block": "furnace", "input": {"item": "minecraft:chest"}, "makes": 1}],
        }
        world = experiment_world(
            inventory={"chest": 1, "coal": 1},
            visible_blocks=frozenset(),
            reachable=frozenset({"furnace"}),
        )
        plan = expand(
            ["smelt minecraft:chest 1 in furnace"], world, recipes_with({"cooked_chest": cooked_chest})
        )
        self.assertEqual(plan, ["smelt minecraft:chest 1 in furnace"])

    def test_eating_is_checked_against_the_worst_food_slot_order(self):
        world = experiment_world(inventory={"apple": 1, "cooked_chicken": 1}, visible_blocks=frozenset())
        message = problem(["eat", "give cooked_chicken 1"], world, recipes_with())
        self.assertIn("would have 0 cooked_chicken", message)
        world = experiment_world(inventory={"apple": 1, "cooked_chicken": 2}, visible_blocks=frozenset())
        self.assertEqual(
            expand(["eat", "give cooked_chicken 1"], world, recipes_with()), ["eat", "give cooked_chicken 1"]
        )


class SecondReviewRegressionTests(unittest.TestCase):
    def test_an_all_move_removes_the_whole_uncertain_amount(self):
        world = experiment_world(inventory={"apple": 1, "cooked_chicken": 2}, visible_blocks=frozenset())
        message = problem(["eat", "give cooked_chicken all", "eat"], world, recipes_with())
        self.assertIn('step 3 "eat"', message)
        self.assertIn("no food", message)
        world = experiment_world(inventory={"apple": 2, "cooked_chicken": 2}, visible_blocks=frozenset())
        steps = ["eat", "give cooked_chicken all", "eat"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)

    def test_make_uses_the_guaranteed_tag_pool_total(self):
        world = experiment_world(inventory={"oak_planks": 3, "birch_planks": 2}, visible_blocks=frozenset())
        self.assertEqual(expand(["craft stick 4", "make stick 8"], world, recipes_with()), ["craft stick 8"])
        self.assertEqual(
            expand(["make wooden_pickaxe 1"], world, recipes_with()), ["craft stick 4", "craft wooden_pickaxe 1"]
        )

    def test_smelt_checks_only_input_and_output_progress_resumes_after_collect(self):
        world = experiment_world(
            inventory={"sand": 72, "coal_block": 2}, visible_blocks=frozenset(), reachable=frozenset({"furnace"})
        )
        steps = ["smelt sand 40 in furnace", "wait 400", "smelt sand 32 in furnace",
                 "collect from furnace", "wait 320", "collect from furnace"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)
        world = experiment_world(
            inventory={"sand": 65, "coal_block": 2}, visible_blocks=frozenset(), reachable=frozenset({"furnace"})
        )
        steps = ["smelt sand 64 in furnace", "wait 600", "wait 40", "smelt sand 1 in furnace",
                 "wait 5", "collect from furnace", "wait 5", "collect from furnace"]
        message = problem(steps, world, recipes_with())
        self.assertIn("nothing in the furnace is finished yet", message)

    def test_make_can_mine_a_shears_drop_when_shears_are_held(self):
        world = experiment_world(inventory={"shears": 1}, visible_blocks=frozenset({"vine"}))
        self.assertEqual(
            expand(["make vine 1", "give vine 1"], world, recipes_with()), ["mine vine 1", "give vine 1"]
        )


class ThirdReviewRegressionTests(unittest.TestCase):
    def test_make_smelting_collects_a_previous_output_before_using_the_furnace(self):
        world = experiment_world(
            inventory={"sand": 1, "raw_iron": 1, "coal": 2},
            visible_blocks=frozenset(),
            reachable=frozenset({"furnace"}),
        )
        self.assertEqual(
            expand(["smelt sand 1", "wait 10", "make iron_ingot 1"], world, recipes_with()),
            ["smelt sand 1", "wait 10", "collect from furnace",
             "smelt raw_iron 1 in furnace", "wait 10", "collect from furnace"],
        )
        world = experiment_world(
            inventory={"sand": 2, "raw_iron": 1, "coal": 2},
            visible_blocks=frozenset(),
            reachable=frozenset({"furnace"}),
        )
        self.assertEqual(
            expand(["smelt sand 2", "wait 10", "make iron_ingot 1"], world, recipes_with()),
            ["smelt sand 2", "wait 10", "collect from furnace", "wait 10", "collect from furnace",
             "smelt raw_iron 1 in furnace", "wait 10", "collect from furnace"],
        )


class EverythingStepTests(unittest.TestCase):
    def test_everything_stays_one_chain_step_even_with_many_types(self):
        inventory = {f"item_{index:02d}": 1 for index in range(17)}
        world = experiment_world(inventory=inventory, visible_blocks=frozenset())
        for step in ("give everything", "drop everything", "put everything"):
            with self.subTest(step=step):
                self.assertEqual(expand([step], world, recipes_with()), [step])

    def test_put_everything_keeps_an_explicit_barrel(self):
        world = experiment_world(
            inventory={"oak_log": 3, "apple": 2},
            visible_blocks=frozenset(),
            reachable=frozenset({"barrel"}),
        )
        self.assertEqual(expand(["put everything into barrel"], world, recipes_with()), ["put everything into barrel"])

    def test_everything_is_accepted_when_uncertain_tag_leftovers_may_remain(self):
        world = experiment_world(
            inventory={"oak_planks": 2, "birch_planks": 1}, visible_blocks=frozenset()
        )
        steps = ["make stick 4", "give stick 4", "give everything"]
        self.assertEqual(expand(steps, world, recipes_with()), ["craft stick 4", "give stick 4", "give everything"])

    def test_everything_is_refused_when_interchangeable_ingredients_are_certainly_used_up(self):
        world = experiment_world(
            inventory={"oak_planks": 1, "birch_planks": 1}, visible_blocks=frozenset()
        )
        message = problem(["make stick 4", "give stick 4", "give everything"], world, recipes_with())
        self.assertIn('step 3 "give everything": the Bot has nothing to give', message)

    def test_everything_is_accepted_after_an_uncertain_until_mine(self):
        world = experiment_world(inventory={}, visible_blocks=frozenset({"dirt"}))
        steps = ["mine dirt until night", "put everything"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)

    def test_an_all_move_removes_even_the_uncertain_amount_of_that_type(self):
        world = experiment_world(inventory={}, visible_blocks=frozenset({"dirt"}))
        message = problem(["mine dirt until night", "give dirt all", "drop everything"], world, recipes_with())
        self.assertIn('step 3 "drop everything": the Bot has nothing to drop', message)

    def test_uncertainty_about_another_type_is_enough_to_accept_everything(self):
        world = experiment_world(inventory={"apple": 1, "cooked_chicken": 2}, visible_blocks=frozenset())
        steps = ["eat", "give cooked_chicken all", "drop everything"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)

    def test_a_certainly_empty_inventory_at_that_point_is_a_plan_problem(self):
        world = experiment_world(inventory={})
        for step, skill in (
            ("give everything", "give"),
            ("drop everything", "drop"),
            ("put everything", "put"),
        ):
            with self.subTest(step=step):
                self.assertEqual(
                    problem([step], world, recipes_with()),
                    f'step 1 "{step}": the Bot has nothing to {skill}',
                )
        world = experiment_world(inventory={}, reachable=frozenset({"barrel"}))
        self.assertEqual(
            problem(["put everything into barrel"], world, recipes_with()),
            'step 1 "put everything into barrel": the Bot has nothing to put',
        )
        world = experiment_world(inventory={"apple": 1})
        message = problem(["give apple 1", "drop everything"], world, recipes_with())
        self.assertIn('step 2 "drop everything": the Bot has nothing to drop', message)

    def test_later_steps_see_an_empty_inventory_until_something_new_arrives(self):
        world = experiment_world(inventory={"apple": 1}, visible_blocks=frozenset({"dirt"}))
        message = problem(["drop everything", "give apple 1"], world, recipes_with())
        self.assertIn('step 2 "give apple 1": the Bot would have 0 apple at that point', message)
        steps = ["drop everything", "mine dirt 1", "give dirt 1"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)

    def test_put_everything_does_not_leave_the_stored_items_in_the_main_inventory(self):
        world = experiment_world(inventory={"apple": 1}, visible_blocks=frozenset())
        message = problem(["put everything", "give apple 1"], world, recipes_with())
        self.assertIn('step 2 "give apple 1": the Bot would have 0 apple at that point', message)

    def test_everything_is_reserved_as_a_plain_item_type(self):
        for step in ("give everything 1", "drop everything all", "put everything 2 into chest", "craft everything"):
            with self.subTest(step=step):
                self.assertIn("everything", problem([step], experiment_world(), recipes_with()))
        world = experiment_world(inventory={"everything": 1}, visible_blocks=frozenset())
        self.assertEqual(
            expand(["give minecraft:everything 1"], world, recipes_with()),
            ["give minecraft:everything 1"],
        )


class SimulationTests(unittest.TestCase):
    def test_collect_before_enough_waiting_is_a_plan_problem(self):
        steps = ["smelt raw_iron 3 in furnace", "wait 9", "collect from furnace"]
        world = experiment_world(inventory={"raw_iron": 3, "coal": 1}, visible_blocks=frozenset())
        message = problem(steps, world, recipes_with())
        self.assertIn('step 3 "collect from furnace"', message)
        self.assertIn("nothing in the furnace is finished yet", message)
        steps[1] = "wait 30"
        self.assertEqual(expand(steps, world, recipes_with()), steps)

    def test_a_model_written_craft_with_missing_ingredients_is_not_silently_expanded(self):
        world = experiment_world(inventory={"oak_planks": 1}, visible_blocks=frozenset({"oak_log"}))
        message = problem(["craft stick 4"], world, recipes_with())
        self.assertIn("does not have the ingredients for stick", message)

    def test_a_model_written_craft_may_use_mixed_kinds_for_one_tag(self):
        world = experiment_world(inventory={"oak_planks": 1, "birch_planks": 1}, visible_blocks=frozenset())
        self.assertEqual(expand(["craft stick 4"], world, recipes_with()), ["craft stick 4"])

    def test_a_model_written_smelt_can_feed_a_later_craft(self):
        world = experiment_world(inventory={"raw_iron": 3, "coal": 1, "stick": 2}, visible_blocks=frozenset())
        steps = ["smelt raw_iron 3 in furnace", "wait 30", "collect from furnace", "craft iron_pickaxe 1"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)

    def test_an_unqualified_smelting_block_name_is_accepted(self):
        chicken = {
            "crafting": [],
            "smelting": [{"block": "furnace", "input": {"item": "minecraft:raw_chicken"}, "makes": 1}],
        }
        world = experiment_world(inventory={"raw_chicken": 2, "coal": 1}, visible_blocks=frozenset())
        plan = expand(["make cooked_chicken 2"], world, recipes_with({"cooked_chicken": chicken}))
        self.assertEqual(plan, ["smelt raw_chicken 2 in furnace", "wait 20", "collect from furnace"])

    def test_stop_is_only_valid_as_the_single_step(self):
        self.assertEqual(expand(["stop"], experiment_world(), recipes_with()), ["stop"])
        message = problem(["come", "stop"], experiment_world(), recipes_with())
        self.assertIn("stop must be the only step", message)
        message = problem(["make stone_pickaxe 1", "stop"], experiment_world(), recipes_with())
        self.assertIn("stop must be the only step", message)

    def test_a_hit_without_a_count_must_be_last_and_needs_the_entity_nearby(self):
        self.assertEqual(expand(["hit zombie"], experiment_world(), recipes_with()), ["hit zombie"])
        message = problem(["hit zombie", "come"], experiment_world(), recipes_with())
        self.assertIn("hit without a count never ends", message)
        message = problem(["hit spider 1"], experiment_world(), recipes_with())
        self.assertIn("no spider is nearby", message)

    def test_take_trusts_the_unknown_chest_contents_and_put_needs_the_items(self):
        world = experiment_world(inventory={})
        steps = ["take diamond 2 from chest", "give diamond 2"]
        self.assertEqual(expand(steps, world, recipes_with()), steps)
        message = problem(["put diamond 2 into chest"], world, recipes_with())
        self.assertIn("would have 0 diamond", message)

    def test_hold_and_eat_need_items_and_eat_consumes_one_food(self):
        world = experiment_world(inventory={"apple": 1})
        self.assertEqual(expand(["eat"], world, recipes_with()), ["eat"])
        message = problem(["eat", "give apple 1"], world, recipes_with())
        self.assertIn("would have 0 apple", message)
        message = problem(["hold apple"], experiment_world(inventory={}), recipes_with())
        self.assertIn("would have 0 apple", message)

    def test_mining_needs_a_visible_block_and_a_harvest_tool(self):
        message = problem(["mine stone 1"], experiment_world(visible_blocks=frozenset()), recipes_with())
        self.assertIn("stone is not visible nearby", message)
        world = experiment_world(inventory={}, visible_blocks=frozenset({"stone"}))
        message = problem(["mine stone 1"], world, recipes_with())
        self.assertIn("needs one of its harvest tools", message)

    def test_the_drop_table_rewrites_blocks_and_counts_multi_drop_blocks_conservatively(self):
        world = experiment_world(inventory={}, visible_blocks=frozenset({"grass_block"}))
        self.assertEqual(expand(["make dirt 1"], world, recipes_with()), ["mine grass_block 1"])
        world = experiment_world(inventory={}, visible_blocks=frozenset({"clay"}))
        self.assertEqual(expand(["make clay_ball 5"], world, recipes_with()), ["mine clay 2"])

    def test_names_are_case_insensitive_and_minecraft_namespaces_become_bare_lowercase_names(self):
        world = experiment_world(inventory={"minecraft:DIAMOND": 2})
        self.assertEqual(expand(["GIVE minecraft:DIAMOND 1"], world, recipes_with()), ["give diamond 1"])
        self.assertEqual(expand(["make minecraft:STONE_PICKAXE 1"], experiment_world(), recipes_with()), [])

    def test_wait_steps_over_six_hundred_seconds_are_split(self):
        world = experiment_world(inventory={"raw_chicken": 64, "coal": 8}, visible_blocks=frozenset())
        plan = expand(["make cooked_chicken 64"], world, recipes_with())
        self.assertEqual(
            plan,
            ["smelt raw_chicken 64 in furnace", "wait 600", "wait 40", "collect from furnace"],
        )
        world = experiment_world(inventory={"raw_chicken": 65, "coal_block": 2}, visible_blocks=frozenset())
        plan = expand(["make cooked_chicken 65"], world, recipes_with())
        self.assertEqual(
            plan,
            ["smelt raw_chicken 64 in furnace", "wait 600", "wait 40", "collect from furnace",
             "smelt raw_chicken 1 in furnace", "wait 10", "collect from furnace"],
        )

    def test_chain_syntax_limits_are_plan_problems(self):
        cases = (
            ("walk forward 601", "walk: seconds must be 1-600"),
            ("wait 601", "wait: seconds must be 1-600"),
            ("jump 65", "jump: count must be 1-64"),
            ("craft stick 65", "craft: count must be 1-64"),
            ("dance", "unknown skill dance"),
        )
        for step, expected in cases:
            with self.subTest(step=step):
                self.assertIn(expected, problem([step], experiment_world(), recipes_with()))


if __name__ == "__main__":
    unittest.main()
