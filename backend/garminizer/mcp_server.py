"""MCP server for Claude Desktop: log meals and compare intake with Garmin's energy expenditure.

`garminizer mcp` serves the Model Context Protocol over stdio. Claude Desktop starts it as a
subprocess and speaks JSON-RPC over stdin/stdout, so nothing else may ever reach stdout: logging
goes to stderr, and while serving the SDK points fd 1 at stderr. Claude does the food
recognition and the nutrient estimate; this server validates and stores the result locally and
answers with the day so far. See docs/claude-desktop.md.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, redirect_stdout
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from garminizer import __version__
from garminizer.athlete import AthleteClock, athlete_clock
from garminizer.goal import service as goal_service
from garminizer.goal.schemas import GoalView
from garminizer.nutrition import service
from garminizer.nutrition.schemas import (
    Confidence,
    MealType,
    NutritionItemIn,
    NutritionMeal,
    NutritionMealIn,
    NutritionMealPatch,
    NutritionTargets,
    NutritionTotalsIn,
)

log = logging.getLogger("garminizer.mcp")
Clock = Callable[[], datetime]

INSTRUCTIONS = """\
Garminizer is the user's own local Garmin data warehouse. With these tools you keep their food
diary: when the user shows or describes something they ate or drank, estimate foods, portions,
calories and macros yourself and store it with log_meal. Then compare what they ate with the
energy Garmin measured (get_day_nutrition, get_energy_context). Energy is in kcal, nutrients in
grams, times are the athlete's local time. Fix a wrong entry with update_meal instead of
logging it twice; check list_recent_meals first when the user refers to an earlier meal. The
numbers are estimates: say so briefly, never invent meals the user did not mention, and give
no medical advice beyond general sports-nutrition guidance.

Weight goal (get_weight_goal): when the user follows one, a weighted 3-day weight trend (not a
single weigh-in) is compared with a target line that falls by the planned rate, with a weekly
checkpoint. After every logged meal show the energy balance that log_meal returns
(energy_balance; other days: get_energy_balance) as a short table: intake, baseline (rest +
everyday life), training (active calories only), total burn, balance (negative = deficit) and
the goal's daily target; say so while the day is not over. The week matters more than a single
day. Weigh-ins and activities arrive from Garmin automatically every hour.

Training notes & activity context (search_training_notes, get_activity_context, add_training_note):
use these when reviewing rides/races or planning training to read the user's qualitative notes
(race tactics, bike fit, soreness, lifting logs) alongside Garmin power/HR metrics."""

ESTIMATION_GUIDE = """\
How to estimate (photo or description):
1. Identify every food and drink separately: main components, sides, bread, sauces, dressings,
   toppings, cooking fat and sugary drinks. Hidden calories matter most: frying oil or butter
   (1 tbsp oil = 13.5 g = about 120 kcal), dressings, mayonnaise, cheese, nuts, sugar in coffee.
2. Estimate each portion in grams (cooked weight for cooked food). Visual cues: a dinner plate
   is about 26-27 cm across, a side plate 20 cm, a fork 19 cm; a palm-sized piece of meat or
   fish is 100-120 g, a fist of cooked rice or pasta 150-180 g, a thumb of butter or peanut
   butter about 15 g. Read package labels when they are visible.
3. Take nutrient values per 100 g from standard references (USDA FoodData Central, the German
   BLS, or the label) and scale them to the portion. Per item give kcal, protein_g, carbs_g,
   fat_g and fiber_g; 4 x protein + 4 x carbs + 9 x fat (+ 7 x alcohol) should be close to kcal.
4. Call log_meal once per meal with one entry per food in `items`; meal totals are the sum of
   the items. Use `totals` only for values you know better (a label) or for nutrients the items
   lack (sugar_g, saturated_fat_g, sodium_mg, alcohol_g, water_ml).
5. Put your assumptions in `notes` (e.g. 'assumed 1 tbsp olive oil, 180 g cooked pasta') and
   set `confidence`: high = weighed or from a label, medium = clear photo or description,
   low = rough guess.
6. `eaten_at` is the local time the meal was eaten ('HH:MM' for today or 'YYYY-MM-DDTHH:MM');
   leave it out for 'just now'. meal_type is inferred from the time when missing."""

LOG_MEAL = f"""\
Store a meal, snack or drink the user had, with the calories and macros YOU estimated.

{ESTIMATION_GUIDE}

Returns the stored meal (meal_id, totals, items), warnings (macro_kcal_mismatch when the macros
do not add up to the kcal: the meal is stored anyway, consider fixing it with update_meal) and
the day so far: intake against the targets, what is left, Garmin's calories burned so far and
the energy balance (intake minus burn). It also returns energy_balance: the day's intake
against the computed burn (BMR x activity factor + active training calories), the weight
goal's daily target balance and what is left to eat until that target. Tell the user the
totals briefly, show the energy balance table, mention the main assumptions and offer to
correct portions with update_meal(meal_id, ...)."""

GET_DAY = """\
One day of the food diary: every meal with its items and meal_id, the day's totals (kcal,
protein, carbs, fat, fibre, ...), the targets and what is left, Garmin's calories burned
(total, active, BMR; for today: so far), the burn used for the balance (baseline plus the
activities' active calories, so a workout counts before Garmin's daily total has caught up),
the energy balance (intake minus that burn; negative = deficit), body weight and protein per
kg."""

LIST_RECENT = """\
Meals of the last `days` days (newest first), grouped by day with day totals, each meal with
meal_id, local time, type, kcal, macros and a short item list. Use it to find a meal to update
or delete, or to look at eating patterns."""

UPDATE_MEAL = """\
Correct a logged meal. Only the arguments you pass change. `items` replaces ALL items of the
meal and recomputes kcal and macros from them (unless you pass `totals`); pass the complete new
item list. Moving `eaten_at` to another day moves the meal there. Returns the updated meal,
warnings and the summary of its day."""

DELETE_MEAL = """\
Delete a logged meal (and its items) by meal_id, e.g. when it was logged twice. Ask the user
first unless they asked for it. Returns the deleted meal and the new summary of its day."""

GET_TARGETS = """\
The user's daily nutrition targets (kcal, protein_g, carbs_g, fat_g, fiber_g, or protein per kg
of body weight), the effective protein target, the latest body weight and Garmin's average total
burn of the last 28 days (a starting point when the user wants help choosing targets)."""

SET_TARGETS = """\
Set daily nutrition targets. Only the values you pass change; list fields in `clear` to remove
a target. protein_g_per_kg (e.g. 1.6-2.0 for endurance athletes) is used when protein_g is not
set. Only set targets the user asked for or agreed to."""

ENERGY_CONTEXT = """\
What Garmin knows about a day's energy expenditure and training: calories burned (total,
active, BMR; so far for today), steps, the activities with their calories and training load,
fitness/fatigue/form (CTL/ATL/TSB), training status and readiness, the average burn of the 7
days before, and the food logged that day with the balance. Use it to advise on fuelling
(e.g. more carbohydrate after a long run) and recovery."""

ENERGY_BALANCE = """\
The energy balance of a day: intake (logged meals) against the burn Garminizer computes:
baseline = resting energy (mean of Mifflin-St Jeor, Harris-Benedict and, with body fat,
Katch-McArdle; Garmin's BMR when profile values are missing) x activity factor (everyday life
without training), plus training = the activities' active calories (Garmin's calories minus
their resting share, so rest is not counted twice). balance = intake - burn (negative =
deficit); target_balance_kcal is the daily balance the weight goal needs, left_to_target_kcal
what can still be eaten to end on it. Also the 7 completed days up to the day (`week`) and
Garmin's own total burn for comparison. Show it as a short table."""

GET_WEIGHT_GOAL = """\
The user's weight goal: settings (start, start weight, rate per week, end, checkpoint weekday,
accepted checkpoints), today's status (trend, target, deviation, on plan, change since start,
next checkpoint, latest body fat / muscle / water, last 7 days' energy balance), every
checkpoint with its verdict (reached = trend below target, the line restarts from the trend;
accepted = counted as reached by the user; missed; no_weigh_in; upcoming), the body-fat trend
(EWMA, half-life 4 days) and its 21-day regression slope, and the last `days` days of the log
(weight, trend, target, intake, burn, balance). configured=false when no goal is set."""

SET_WEIGHT_GOAL = """\
Create or change the weight goal. Only the values you pass change; a new goal needs start_day,
start_weight_kg, rate_kg_per_week and end_day. checkpoint_weekday: 0 = Monday .. 6 = Sunday
(default Sunday). activity_factor (default 1.25, desk job with some walking) turns resting
energy into everyday burn. sex, height_cm and birth_date override the Garmin profile for the
BMR formulas. Only set what the user asked for or agreed to."""

SET_CHECKPOINT = """\
Count a weekly checkpoint as reached although the trend was above the target (accepted=true),
or undo that (accepted=false). The line then restarts from the target of that day (never from
the higher trend), so it does not move up. Only when the user asks for it."""

PHOTO_PROMPT = f"""\
Log a meal from the attached photo (or my description) in Garminizer.

{ESTIMATION_GUIDE}

Then:
- Show me a short table of the items (portion in g, kcal, protein, carbs, fat) and the totals.
- Tell me how the day looks now: intake against my targets, what is left, and the energy
  balance table (intake, baseline, training, total burn, balance, target).
- If you were unsure about a portion, ask me and correct it with update_meal."""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
ADDITIVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
CHANGES = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)

_HH_MM = re.compile(r"(\d{1,2}):(\d{2})")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


# --- argument parsing ------------------------------------------------------------------------


def parse_eaten_at(value: str | None, tz: ZoneInfo, now: datetime) -> datetime | None:
    """'HH:MM' (today, or yesterday when that is more than an hour ahead) or ISO date-time.

    Naive date-times stay naive: the service reads them as the athlete's local time.
    """
    if value is None or not value.strip():
        return None
    raw = value.strip()
    hm = _HH_MM.fullmatch(raw)
    if hm:
        hour, minute = int(hm.group(1)), int(hm.group(2))
        if hour > 23 or minute > 59:
            raise ToolError(f"eaten_at {raw!r} is not a valid time of day")
        when = datetime.combine(now.astimezone(tz).date(), time(hour, minute), tz)
        if when > now + timedelta(hours=1):
            when -= timedelta(days=1)
        return when
    if _DATE.fullmatch(raw):
        raise ToolError(f"eaten_at {raw!r} has no time; use 'YYYY-MM-DDTHH:MM' (local time)")
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise ToolError(
            f"eaten_at {raw!r} is not a time; use 'HH:MM' (today) or 'YYYY-MM-DDTHH:MM' "
            "(local time)"
        ) from None


def parse_day(value: str | None, tz: ZoneInfo, now: datetime) -> date:
    """None / 'today' / 'yesterday' / 'YYYY-MM-DD' (a date-time is cut to its date)."""
    today = now.astimezone(tz).date()
    raw = (value or "").strip().lower()
    if raw in {"", "today"}:
        return today
    if raw == "yesterday":
        return today - timedelta(days=1)
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        raise ToolError(
            f"day {value!r} is not a date; use 'YYYY-MM-DD', 'today' or 'yesterday'"
        ) from None


def _validated[T: BaseModel](model: type[T], **values: Any) -> T:
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        raise ToolError(_validation_message(exc)) from None


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "input"
        parts.append(f"{loc}: {err['msg']}")
    return "invalid input - " + "; ".join(parts)


def _round(value: float | None) -> float | None:
    return None if value is None else round(value)


def _portion(item: Any) -> str:
    if item.grams is not None:
        return f"{item.grams:g} g"
    if item.amount is not None:
        return f"{item.amount:g} {item.unit or ''}".strip()
    return "portion"


def compact_meal(meal: NutritionMeal) -> dict[str, Any]:
    """A meal in a few tokens: what Claude needs to refer to it again."""
    return {
        "meal_id": meal.meal_id,
        "day": meal.day.isoformat(),
        "time": meal.eaten_at.strftime("%H:%M"),
        "meal_type": meal.meal_type,
        "name": meal.name,
        "kcal": _round(meal.kcal),
        "protein_g": meal.protein_g,
        "carbs_g": meal.carbs_g,
        "fat_g": meal.fat_g,
        "fiber_g": meal.fiber_g,
        "items": [f"{i.food} ({_portion(i)}): {i.kcal:.0f} kcal" for i in meal.items],
        "confidence": meal.confidence,
        "source": meal.source,
    }


# --- server ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Runtime:
    factory: sessionmaker[Session]
    fallback_tz: str
    now: Clock

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """One database transaction per tool call; service errors become tool errors."""
        session = self.factory()
        try:
            yield session
            session.commit()
        except service.MealNotFoundError as exc:
            session.rollback()
            raise ToolError(f"{exc}; list_recent_meals shows the meal ids") from None
        except (service.NutritionError, goal_service.GoalError) as exc:
            session.rollback()
            raise ToolError(str(exc)) from None
        except OperationalError:
            session.rollback()
            log.exception("database error")
            raise ToolError(
                "The Garminizer database is not reachable. Is Garminizer (Docker) running?"
            ) from None
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def clock(self, session: Session) -> AthleteClock:
        """The athlete's clock, with "now" fixed for the whole tool call."""
        moment = self.now()
        return athlete_clock(session, self.fallback_tz, now=lambda: moment)

    def meal_result(
        self, session: Session, meal: NutritionMeal, clock: AthleteClock
    ) -> dict[str, Any]:
        day = service.day_summary(session, meal.day, clock=clock)
        balance = goal_service.energy_balance(session, meal.day, clock=clock)
        return {
            "meal": meal.model_dump(mode="json"),
            "warnings": [w.model_dump(mode="json") for w in meal.warnings],
            "day_summary": day.model_dump(mode="json"),
            "energy_balance": balance.model_dump(mode="json"),
        }

    def targets_view(self, session: Session, targets: NutritionTargets) -> dict[str, Any]:
        view = service.targets_view(session, targets, clock=self.clock(session))
        return view.model_dump(mode="json")


def build_server(
    factory: sessionmaker[Session], *, fallback_tz: str = "UTC", clock: Clock | None = None
) -> MCPServer[Any]:
    """The Garminizer MCP server; every tool call runs in its own database transaction."""
    server: MCPServer[Any] = MCPServer(
        name="garminizer",
        title="Garminizer meal log and weight goal",
        description=(
            "Log meals, calories and macros; energy balance against Garmin's activities and a "
            "weight goal with a weighted trend, target line and weekly checkpoints."
        ),
        instructions=INSTRUCTIONS,
        version=__version__,
    )
    rt = _Runtime(factory, fallback_tz, clock or (lambda: datetime.now(UTC)))
    _register_meal_tools(server, rt)
    _register_day_tools(server, rt)
    _register_target_tools(server, rt)
    _register_goal_tools(server, rt)
    _register_note_tools(server, rt)

    @server.prompt(
        name="log-meal-from-photo",
        title="Log a meal from a photo",
        description="Estimate a meal from a photo or description and log it in Garminizer.",
    )
    def log_meal_from_photo(
        details: Annotated[
            str | None, Field(description="Anything to add, e.g. 'half portion, no dressing'")
        ] = None,
    ) -> str:
        return PHOTO_PROMPT + (f"\n\nDetails from me: {details.strip()}" if details else "")

    return server


def _register_meal_tools(server: MCPServer[Any], rt: _Runtime) -> None:
    @server.tool(
        name="log_meal",
        title="Log a meal",
        description=LOG_MEAL,
        annotations=ADDITIVE,
        structured_output=False,
    )
    def log_meal(
        name: Annotated[
            str, Field(description="Short name of the meal, e.g. 'Spaghetti bolognese, salad'")
        ],
        items: Annotated[
            list[NutritionItemIn] | None,
            Field(description="One entry per food or drink with its portion and nutrients"),
        ] = None,
        eaten_at: Annotated[
            str | None,
            Field(
                description="Local time eaten: 'HH:MM' (today) or 'YYYY-MM-DDTHH:MM'. Default: now"
            ),
        ] = None,
        meal_type: Annotated[
            MealType | None,
            Field(description="breakfast, lunch, dinner, snack or drink (default: from time)"),
        ] = None,
        notes: Annotated[
            str | None, Field(description="Assumptions behind the estimate (portions, oil ...)")
        ] = None,
        confidence: Annotated[
            Confidence | None,
            Field(description="high = weighed/label, medium = clear photo, low = rough guess"),
        ] = None,
        totals: Annotated[
            NutritionTotalsIn | None,
            Field(description="Optional meal totals that override the sum of the items"),
        ] = None,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            data = _validated(
                NutritionMealIn,
                name=name,
                eaten_at=parse_eaten_at(eaten_at, clock.zone, clock.now_utc()),
                meal_type=meal_type,
                items=items or [],
                totals=totals,
                notes=notes,
                confidence=confidence,
            )
            meal = service.log_meal(s, data, source="claude", clock=clock)
            log.info("logged meal %s (%s kcal)", meal.meal_id, round(meal.kcal))
            return {"stored": True, **rt.meal_result(s, meal, clock)}

    @server.tool(
        name="update_meal",
        title="Correct a meal",
        description=UPDATE_MEAL,
        annotations=CHANGES,
        structured_output=False,
    )
    def update_meal(
        meal_id: Annotated[int, Field(description="meal_id from log_meal or list_recent_meals")],
        name: Annotated[str | None, Field(description="New name")] = None,
        items: Annotated[
            list[NutritionItemIn] | None,
            Field(description="The complete new item list (replaces all items)"),
        ] = None,
        eaten_at: Annotated[
            str | None, Field(description="New local time: 'HH:MM' or 'YYYY-MM-DDTHH:MM'")
        ] = None,
        meal_type: Annotated[MealType | None, Field(description="New meal type")] = None,
        notes: Annotated[str | None, Field(description="New notes")] = None,
        confidence: Annotated[Confidence | None, Field(description="New confidence")] = None,
        totals: Annotated[
            NutritionTotalsIn | None, Field(description="Totals to set explicitly")
        ] = None,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            given = {
                "name": name,
                "items": items,
                "eaten_at": parse_eaten_at(eaten_at, clock.zone, clock.now_utc()),
                "meal_type": meal_type,
                "notes": notes,
                "confidence": confidence,
                "totals": totals,
            }
            patch = _validated(
                NutritionMealPatch, **{k: v for k, v in given.items() if v is not None}
            )
            meal = service.update_meal(s, meal_id, patch, clock=clock)
            return {"updated": True, **rt.meal_result(s, meal, clock)}

    @server.tool(
        name="delete_meal",
        title="Delete a meal",
        description=DELETE_MEAL,
        annotations=CHANGES,
        structured_output=False,
    )
    def delete_meal(
        meal_id: Annotated[int, Field(description="meal_id of the meal to delete")],
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            meal = service.delete_meal(s, meal_id, clock=clock)
            day = service.day_summary(s, meal.day, clock=clock)
            return {"deleted": compact_meal(meal), "day_summary": day.model_dump(mode="json")}


def _register_day_tools(server: MCPServer[Any], rt: _Runtime) -> None:
    @server.tool(
        name="get_day_nutrition",
        title="Day of food diary",
        description=GET_DAY,
        annotations=READ_ONLY,
        structured_output=False,
    )
    def get_day_nutrition(
        day: Annotated[
            str | None, Field(description="'YYYY-MM-DD', 'today' or 'yesterday' (default today)")
        ] = None,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            d = parse_day(day, clock.zone, clock.now_utc())
            out = service.get_day(s, d, clock=clock)
            return out.model_dump(mode="json")

    @server.tool(
        name="list_recent_meals",
        title="Recent meals",
        description=LIST_RECENT,
        annotations=READ_ONLY,
        structured_output=False,
    )
    def list_recent_meals(
        days: Annotated[int, Field(ge=1, le=60, description="How many days back (1-60)")] = 7,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            today = parse_day(None, clock.zone, clock.now_utc())
            start = today - timedelta(days=days - 1)
            meals = service.list_meals(
                s, start, today + timedelta(days=1), clock=clock, newest_first=True
            )
            by_day: dict[date, list[NutritionMeal]] = {}
            for meal in meals:
                by_day.setdefault(meal.day, []).append(meal)
            return {
                "from": start.isoformat(),
                "to": today.isoformat(),
                "meals": len(meals),
                "days": [
                    {
                        "day": d.isoformat(),
                        "totals": service.day_totals(day_meals).model_dump(mode="json"),
                        "meals": [compact_meal(x) for x in day_meals],
                    }
                    for d, day_meals in by_day.items()
                ],
            }

    @server.tool(
        name="get_energy_context",
        title="Garmin energy and training",
        description=ENERGY_CONTEXT,
        annotations=READ_ONLY,
        structured_output=False,
    )
    def get_energy_context(
        day: Annotated[
            str | None, Field(description="'YYYY-MM-DD', 'today' or 'yesterday' (default today)")
        ] = None,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            d = parse_day(day, clock.zone, clock.now_utc())
            ctx = service.energy_context(s, d, clock=clock)
            return ctx.model_dump(mode="json")


def _register_target_tools(server: MCPServer[Any], rt: _Runtime) -> None:
    @server.tool(
        name="get_nutrition_targets",
        title="Nutrition targets",
        description=GET_TARGETS,
        annotations=READ_ONLY,
        structured_output=False,
    )
    def get_nutrition_targets() -> dict[str, Any]:
        with rt.transaction() as s:
            return rt.targets_view(s, service.get_targets(s))

    @server.tool(
        name="set_nutrition_targets",
        title="Set nutrition targets",
        description=SET_TARGETS,
        annotations=CHANGES,
        structured_output=False,
    )
    def set_nutrition_targets(
        kcal: Annotated[float | None, Field(description="Energy target (kcal/day)")] = None,
        protein_g: Annotated[float | None, Field(description="Protein target (g/day)")] = None,
        carbs_g: Annotated[float | None, Field(description="Carbohydrate target (g/day)")] = None,
        fat_g: Annotated[float | None, Field(description="Fat target (g/day)")] = None,
        fiber_g: Annotated[float | None, Field(description="Fibre target (g/day)")] = None,
        protein_g_per_kg: Annotated[
            float | None, Field(description="Protein per kg body weight (used without protein_g)")
        ] = None,
        clear: Annotated[
            list[str] | None, Field(description="Targets to remove, e.g. ['carbs_g']")
        ] = None,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            targets = _validated(
                NutritionTargets,
                kcal=kcal,
                protein_g=protein_g,
                carbs_g=carbs_g,
                fat_g=fat_g,
                fiber_g=fiber_g,
                protein_g_per_kg=protein_g_per_kg,
            )
            stored = service.set_targets(s, targets, merge=True, clear=clear or ())
            return {"saved": True, **rt.targets_view(s, stored)}


LOG_KEYS = {
    "day",
    "weight_kg",
    "trend_kg",
    "target_kg",
    "delta_kg",
    "on_plan",
    "body_fat_pct",
    "intake_kcal",
    "protein_g",
    "training_kcal",
    "burn_kcal",
    "balance_kcal",
}


def compact_goal(v: GoalView, days: int) -> dict[str, Any]:
    """The goal view without the bulky parts (activities, the whole log, every fat point)."""
    out = v.model_dump(
        mode="json", include={"configured", "today", "settings", "target_daily_balance_kcal"}
    )
    out["status"] = v.status.model_dump(mode="json") if v.status else None
    out["checkpoints"] = [c.model_dump(mode="json") for c in v.checkpoints]
    last_fat = v.body_fat[-1] if v.body_fat else None
    reg = v.body_fat_regression
    out["body_fat"] = {
        "latest_pct": last_fat.body_fat_pct if last_fat else None,
        "latest_day": last_fat.day.isoformat() if last_fat else None,
        "trend_pct": last_fat.trend_pct if last_fat else None,
        "regression_pct_per_week": reg.slope_pct_per_week if reg else None,
    }
    out["bmr_today"] = v.bmr_today.model_dump(mode="json") if v.bmr_today else None
    out["recent_days"] = [r.model_dump(mode="json", include=LOG_KEYS) for r in v.days[-days:][::-1]]
    return out


def _register_goal_tools(server: MCPServer[Any], rt: _Runtime) -> None:
    @server.tool(
        name="get_energy_balance",
        title="Energy balance",
        description=ENERGY_BALANCE,
        annotations=READ_ONLY,
        structured_output=False,
    )
    def get_energy_balance(
        day: Annotated[
            str | None, Field(description="'YYYY-MM-DD', 'today' or 'yesterday' (default today)")
        ] = None,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            d = parse_day(day, clock.zone, clock.now_utc())
            return goal_service.energy_balance(s, d, clock=clock).model_dump(mode="json")

    @server.tool(
        name="get_weight_goal",
        title="Weight goal",
        description=GET_WEIGHT_GOAL,
        annotations=READ_ONLY,
        structured_output=False,
    )
    def get_weight_goal(
        days: Annotated[int, Field(ge=1, le=120, description="Log days to include (1-120)")] = 14,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            return compact_goal(goal_service.view(s, clock=rt.clock(s)), days)

    @server.tool(
        name="set_weight_goal",
        title="Set the weight goal",
        description=SET_WEIGHT_GOAL,
        annotations=CHANGES,
        structured_output=False,
    )
    def set_weight_goal(
        start_day: Annotated[str | None, Field(description="'YYYY-MM-DD'")] = None,
        start_weight_kg: Annotated[float | None, Field(description="Weight at the start")] = None,
        rate_kg_per_week: Annotated[
            float | None, Field(description="Planned loss per week (kg), e.g. 0.5")
        ] = None,
        end_day: Annotated[str | None, Field(description="'YYYY-MM-DD'")] = None,
        checkpoint_weekday: Annotated[
            int | None, Field(description="0 = Monday .. 6 = Sunday")
        ] = None,
        activity_factor: Annotated[
            float | None, Field(description="Everyday burn = BMR x factor (default 1.25)")
        ] = None,
        sex: Annotated[str | None, Field(description="'male' or 'female' (BMR)")] = None,
        height_cm: Annotated[float | None, Field(description="Height (BMR)")] = None,
        birth_date: Annotated[str | None, Field(description="'YYYY-MM-DD' (BMR age)")] = None,
    ) -> dict[str, Any]:
        values = {
            "start_day": start_day,
            "start_weight_kg": start_weight_kg,
            "rate_kg_per_week": rate_kg_per_week,
            "end_day": end_day,
            "checkpoint_weekday": checkpoint_weekday,
            "activity_factor": activity_factor,
            "sex": sex.strip().lower() if sex else None,
            "height_cm": height_cm,
            "birth_date": birth_date,
        }
        with rt.transaction() as s:
            goal_service.patch_settings(s, values)
            return {"saved": True, **compact_goal(goal_service.view(s, clock=rt.clock(s)), 7)}

    @server.tool(
        name="set_checkpoint",
        title="Accept a checkpoint",
        description=SET_CHECKPOINT,
        annotations=CHANGES,
        structured_output=False,
    )
    def set_checkpoint(
        day: Annotated[str, Field(description="Checkpoint day 'YYYY-MM-DD'")],
        accepted: Annotated[bool, Field(description="true = count as reached")] = True,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            d = parse_day(day, clock.zone, clock.now_utc())
            goal_service.set_checkpoint(s, d, accepted=accepted)
            return {"saved": True, **compact_goal(goal_service.view(s, clock=clock), 7)}


def _register_note_tools(server: MCPServer[Any], rt: _Runtime) -> None:
    @server.tool(
        name="search_training_notes",
        title="Search training and race notes",
        description=(
            "Search the user's qualitative cycling, track race, and lifting notes by keyword, "
            "category ('cycling' | 'lifting' | 'general'), date range, or activity_id. Returns "
            "each note along with summary metrics of any linked Garmin activity."
        ),
        annotations=READ_ONLY,
        structured_output=False,
    )
    def search_training_notes(
        query: Annotated[
            str | None, Field(description="Optional case-insensitive substring to match")
        ] = None,
        category: Annotated[
            str | None, Field(description="Optional filter: 'cycling', 'lifting', or 'general'")
        ] = None,
        start_day: Annotated[str | None, Field(description="Start date 'YYYY-MM-DD'")] = None,
        end_day: Annotated[str | None, Field(description="End date 'YYYY-MM-DD'")] = None,
        activity_id: Annotated[int | None, Field(description="Filter to one activity_id")] = None,
        limit: Annotated[int, Field(ge=1, le=50, description="Max notes to return")] = 20,
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            clock = rt.clock(s)
            cat: str | None = None
            if category:
                cat = category.strip().lower()
                if cat not in ("cycling", "lifting", "general"):
                    raise ToolError("category must be 'cycling', 'lifting', or 'general'")
            params: dict[str, Any] = {
                "q": f"%{query.strip()}%" if query and query.strip() else None,
                "cat": cat,
                "d0": parse_day(start_day, clock.zone, clock.now_utc()) if start_day else None,
                "d1": parse_day(end_day, clock.zone, clock.now_utc()) if end_day else None,
                "aid": activity_id,
                "limit": limit,
            }
            sql = text(
                """
                SELECT n.note_id, n.day, n.category, n.title, n.body, n.activity_id,
                       COALESCE(a.strava_name, a.name) AS activity_name,
                       a.sport_group, a.duration_s, a.avg_power_w, a.norm_power_w, a.avg_hr
                FROM garmin.training_note n
                LEFT JOIN garmin.activity a ON a.activity_id = n.activity_id
                WHERE (CAST(:q AS text) IS NULL
                       OR COALESCE(n.title, '') ILIKE CAST(:q AS text)
                       OR n.body ILIKE CAST(:q AS text))
                  AND (CAST(:cat AS text) IS NULL OR n.category = CAST(:cat AS text))
                  AND (CAST(:d0 AS date) IS NULL OR n.day >= CAST(:d0 AS date))
                  AND (CAST(:d1 AS date) IS NULL OR n.day <= CAST(:d1 AS date))
                  AND (CAST(:aid AS bigint) IS NULL OR n.activity_id = CAST(:aid AS bigint))
                ORDER BY n.day DESC, n.note_id DESC
                LIMIT :limit
                """
            )
            items = [
                {
                    "note_id": r["note_id"],
                    "day": r["day"].isoformat(),
                    "category": r["category"],
                    "title": r["title"],
                    "body": r["body"],
                    "activity_id": r["activity_id"],
                    "activity_name": r["activity_name"],
                    "sport_group": r["sport_group"],
                    "duration_min": round(r["duration_s"] / 60.0, 1)
                    if r["duration_s"] is not None
                    else None,
                    "avg_power_w": round(r["avg_power_w"], 0)
                    if r["avg_power_w"] is not None
                    else None,
                    "np_w": round(r["norm_power_w"], 0) if r["norm_power_w"] is not None else None,
                    "avg_hr": round(r["avg_hr"], 0) if r["avg_hr"] is not None else None,
                }
                for r in s.execute(sql, params).mappings()
            ]
            return {"count": len(items), "notes": items}

    @server.tool(
        name="get_activity_context",
        title="Get full coaching context for an activity",
        description=(
            "Return metrics, gear, peak power efforts (1s..20m), all notes attached to this "
            "activity, and any nearby lifting/training notes within +/- 2 days so an agent can "
            "understand both numbers and qualitative context."
        ),
        annotations=READ_ONLY,
        structured_output=False,
    )
    def get_activity_context(
        activity_id: Annotated[int, Field(description="Garmin activity_id")],
    ) -> dict[str, Any]:
        with rt.transaction() as s:
            act = (
                s.execute(
                    text(
                        """
                        SELECT activity_id, start_time_local::date AS day,
                               COALESCE(strava_name, name) AS name, sport_group,
                               duration_s, distance_m, avg_power_w, norm_power_w,
                               avg_hr, max_hr, max_cadence, strava_workout_type
                        FROM garmin.activity WHERE activity_id = :id
                        """
                    ),
                    {"id": activity_id},
                )
                .mappings()
                .first()
            )
            if act is None:
                raise ToolError(f"activity {activity_id} not found")
            peaks = {
                f"{int(r['duration_s'])}s": round(float(r["value"]), 1)
                for r in s.execute(
                    text(
                        """
                        SELECT duration_s, value FROM garmin.activity_best_effort
                        WHERE activity_id = :id AND metric = 'power'
                          AND duration_s IN (1, 5, 15, 30, 60, 180, 300, 1200)
                        ORDER BY duration_s
                        """
                    ),
                    {"id": activity_id},
                ).mappings()
            }
            gear = [
                str(r["display_name"])
                for r in s.execute(
                    text(
                        """
                        SELECT g.display_name FROM garmin.activity_gear ag
                        JOIN garmin.gear g ON g.uuid = ag.gear_uuid
                        WHERE ag.activity_id = :id
                        """
                    ),
                    {"id": activity_id},
                ).mappings()
                if r["display_name"]
            ]
            d = act["day"]
            notes = [
                {
                    "note_id": r["note_id"],
                    "day": r["day"].isoformat(),
                    "category": r["category"],
                    "title": r["title"],
                    "body": r["body"],
                    "linked": r["activity_id"] == activity_id,
                }
                for r in s.execute(
                    text(
                        """
                        SELECT note_id, day, category, title, body, activity_id
                        FROM garmin.training_note
                        WHERE activity_id = :id
                           OR day BETWEEN :d0 AND :d1
                        ORDER BY (activity_id = :id) DESC, day DESC
                        """
                    ),
                    {"id": activity_id, "d0": d - timedelta(days=2), "d1": d + timedelta(days=2)},
                ).mappings()
            ]
            return {
                "activity": {
                    "activity_id": act["activity_id"],
                    "day": d.isoformat(),
                    "name": act["name"],
                    "sport_group": act["sport_group"],
                    "is_strava_race": act["strava_workout_type"] == 11,
                    "duration_min": round(act["duration_s"] / 60.0, 1)
                    if act["duration_s"] is not None
                    else None,
                    "distance_km": round(act["distance_m"] / 1000.0, 1)
                    if act["distance_m"] is not None
                    else None,
                    "avg_power_w": act["avg_power_w"],
                    "np_w": act["norm_power_w"],
                    "avg_hr": act["avg_hr"],
                    "max_cadence": act["max_cadence"],
                    "gear": gear,
                    "power_peaks_w": peaks,
                },
                "notes": notes,
            }

    @server.tool(
        name="add_training_note",
        title="Add a training or race note",
        description=(
            "Save a qualitative cycling, race, or lifting note for a date (optionally linked to "
            "an activity_id) so future training reviews have the context."
        ),
        annotations=ADDITIVE,
        structured_output=False,
    )
    def add_training_note(
        day: Annotated[str, Field(description="'YYYY-MM-DD', 'today', or 'yesterday'")],
        body: Annotated[str, Field(description="Note content (tactics, sets/reps, feel, fit)")],
        category: Annotated[
            str, Field(description="'cycling', 'lifting', or 'general'")
        ] = "cycling",
        title: Annotated[str | None, Field(description="Optional short heading")] = None,
        activity_id: Annotated[int | None, Field(description="Optional linked activity_id")] = None,
    ) -> dict[str, Any]:
        cat = category.strip().lower()
        if cat not in ("cycling", "lifting", "general"):
            raise ToolError("category must be 'cycling', 'lifting', or 'general'")
        from garminizer.models.notes import TrainingNote  # noqa: PLC0415

        with rt.transaction() as s:
            clock = rt.clock(s)
            d = parse_day(day, clock.zone, clock.now_utc())
            note = TrainingNote(
                day=d,
                activity_id=activity_id,
                category=cat,
                title=title.strip() if title else None,
                body=body.strip(),
            )
            s.add(note)
            s.flush()
            return {
                "saved": True,
                "note_id": note.note_id,
                "day": d.isoformat(),
                "category": cat,
                "title": note.title,
                "activity_id": note.activity_id,
            }


def main(env_file: Path | None = None) -> None:
    """Entry point of `garminizer mcp`: migrate, then serve over stdio until stdin closes."""
    from garminizer.config import Settings  # noqa: PLC0415 - keep the import graph small
    from garminizer.db import migrate  # noqa: PLC0415

    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(message)s"
    )
    for noisy in ("alembic", "httpx", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings = Settings(_env_file=env_file) if env_file else Settings()
    if env_file is None and "database_url" not in settings.model_fields_set:
        log.warning("DATABASE_URL is not set: using the development default database")
    with redirect_stdout(sys.stderr):  # belt and braces: nothing but JSON-RPC on stdout
        migrate.upgrade(settings.database_url)
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    server = build_server(sessionmaker(engine, expire_on_commit=False), fallback_tz=settings.tz)
    log.info("garminizer MCP server %s ready (stdio)", __version__)
    try:
        server.run("stdio")
    finally:
        engine.dispose()
