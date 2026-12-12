"""Compile sampled activation storage and dispatch from the exact callback ABI."""
from __future__ import annotations

from .block_instance_history import (history_contract, instance_access, instance_attempt_guard,
                                     render_instance_attempt)
from .block_instance_tick_abi import is_block_instance_tick
from .sampled_value_transition import history_field_name, render_history_field, render_value_dispatch, resolve_activation


def bind_sampled_history(behavior, event, sampling, runtime_inputs, condition, value_histories, clock_histories):
    identity = behavior["behavior_id"]
    suffix = condition.removeprefix("matchesBehavior")
    transition = resolve_activation(sampling, event, runtime_inputs)
    storage = ({"instance_history": history_contract(behavior, event, sampling, runtime_inputs)}
               if is_block_instance_tick(event) else {})
    if transition is not None:
        value_histories[identity] = {**transition, "field": history_field_name(suffix), **storage}
    if sampling in {"on_rising_edge", "once_per_sample_value"}:
        clock_histories[identity] = {"field": "activeCondition" + suffix,
                                    "owner_type": event["parameters"][0], "mode": sampling, **storage}
    return transition


def render_history_members(clock_histories, value_histories):
    for plan in clock_histories.values():
        if plan.get("instance_history"):
            continue
        name, owner_type = plan["field"], plan["owner_type"]
        if plan["mode"] == "once_per_sample_value":
            yield (f"private final java.util.Map<{owner_type}, java.lang.Long> {name} = "
                   "new java.util.WeakHashMap<>();")
        else:
            yield (f"private final java.util.Set<{owner_type}> {name} = "
                   "java.util.Collections.newSetFromMap(new java.util.WeakHashMap<>());")
    for plan in value_histories.values():
        if not plan.get("instance_history"):
            yield render_history_field(plan["field"], plan["owner_type"])


def _clock_access(plan, owner, tick):
    field = plan["field"]
    if plan.get("instance_history"):
        read, write, clear = instance_access(plan["instance_history"], owner)
        value = f"java.lang.Long.toString({tick})" if tick is not None else '"active"'
        return f"java.util.Objects.equals({read}, {value})", write + value + ")", clear
    if tick is not None:
        return (f"this.{field}.containsKey({owner}) && this.{field}.get({owner}).longValue() == {tick}",
                f"this.{field}.put({owner}, java.lang.Long.valueOf({tick}))", None)
    return f"this.{field}.contains({owner})", f"this.{field}.add({owner})", f"this.{field}.remove({owner})"


def render_clock_dispatch(plan, *, owner, condition, effect, arguments, inputs, tick=None, after_success=""):
    active = f"this.{condition}({arguments})"
    action = f"this.{effect}({arguments})"
    completed = "    " + after_success + "\n" if after_success else ""
    if plan["mode"] == "once_per_sample_value":
        if tick is None or tick not in inputs:
            raise ValueError("CALLBACK_CYCLIC_TIME_BINDING_NOT_IN_HANDLER")
        applied, write, _ = _clock_access(plan, owner, tick)
        prefix = f"if (!({active})) return;\nif ({applied}) return;\n"
        guard = instance_attempt_guard(plan, owner)
        if guard:
            return guard + "\n" + prefix + "\n".join(render_instance_attempt(
                plan, owner=owner, action=action, commit=write, after_success=after_success))
        return prefix + f"if ({action}) {{\n    {write};\n" + completed + "}"
    applied, write, clear = _clock_access(plan, owner, None)
    prefix = f"if (!({active})) {{\n    {clear};\n    return;\n}}\n"
    guard = instance_attempt_guard(plan, owner)
    if guard:
        lines = render_instance_attempt(plan, owner=owner, action=action, commit=write,
                                        after_success=after_success)
        return (guard + "\n" + prefix + f"if (!({applied})) {{\n"
                + "\n".join("    " + line for line in lines) + "\n}")
    return prefix + f"if (!({applied}) && {action}) {{\n    {write};\n" + completed + "}"


def render_sampled_dispatch(transition, history, *, inputs, condition, effect, arguments, tick, after_success):
    if transition is not None:
        return render_value_dispatch(transition, field=transition["field"], owner=inputs[0],
            condition=condition, effect=effect, arguments=arguments, after_success=after_success)
    return render_clock_dispatch(history, owner=inputs[0], condition=condition, effect=effect,
            arguments=arguments, inputs=inputs, tick=tick, after_success=after_success)
