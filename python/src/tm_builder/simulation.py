"""Bounded execution traces for the CLI and interactive workspace."""

from collections import deque

from mtm.tape import Tape

from tm_builder.definition import MachineDefinition

MAX_STEPS = 10_000_000
SNAPSHOT_LIMIT = 10_000


def _rule(transition, index):
    return {"index": index, "source": transition.source, "to": transition.to,
            "tapes": [list(action) for action in transition.tapes]}


def _reason(status, nondeterministic=False):
    return {"ACCEPT": "An accepting state was reached.",
            "REJECT": "The search was exhausted without an accepting branch." if nondeterministic else "A rejecting state was reached.",
            "HALT": "No transition matches the current state and symbols.",
            "RUNNING": "Execution stopped at the step or configuration limit."}[status]


class _Checkpoints:
    """Resolve setup checkpoints to step numbers while a run is recorded.

    A state criterion fires when the machine enters the state from a different
    state (or starts in it), so a self-loop does not count as a new visit.
    """

    def __init__(self, setup):
        self.items = list(setup.checkpoints) if setup is not None else []
        self.steps = [None] * len(self.items)
        self.visits = {}

    def enter(self, step, state):
        if not any(item.state == state for item in self.items):
            return
        count = self.visits[state] = self.visits.get(state, 0) + 1
        for index, item in enumerate(self.items):
            if item.state == state and item.visit == count:
                self.steps[index] = step

    def scan(self, frames):
        previous = None
        for frame in frames:
            if frame["state"] != previous:
                self.enter(frame["step"], frame["state"])
            previous = frame["state"]

    def result(self, last_step):
        """One entry per checkpoint; step is None when the run never reaches it."""
        return [{"name": item.name,
                 "step": (item.step if item.step is not None and item.step <= last_step else None)
                 if item.state is None else self.steps[index]}
                for index, item in enumerate(self.items)]


def simulate(definition: MachineDefinition, inputs=None, max_steps=1000, *, setup=None, compact=False):
    if type(max_steps) is not int or not 1 <= max_steps <= MAX_STEPS:
        raise ValueError(f"max_steps must be an integer between 1 and {MAX_STEPS}.")
    if definition.model == "nondeterministic":
        return _simulate_nondeterministic(definition, inputs, max_steps, setup=setup)
    machine = definition.create_machine(inputs, setup=setup)
    if compact or max_steps > SNAPSHOT_LIMIT:
        return _simulate_recording(definition, machine, max_steps, setup)
    rules = {(transition.source, tuple(action[0] for action in transition.tapes)): (index, transition)
             for index, transition in enumerate(definition.transitions)}

    def snapshot():
        tapes = []
        for tape in machine.tapes:
            left, right = tape.head - 8, tape.head + 8
            tapes.append({"head": tape.head, "left": left,
                          "cells": [tape.cells.get(i, machine.blank) for i in range(left, right + 1)]})
        return {"state": machine.current_state, "step": machine.step_count, "tapes": tapes}

    frames = [snapshot()]
    checkpoints = _Checkpoints(setup)
    checkpoints.enter(0, machine.current_state)
    status = "ACCEPT" if machine.current_state in machine.accept_states else (
        "REJECT" if machine.current_state in machine.reject_states else "RUNNING")
    while status == "RUNNING" and machine.step_count < max_steps:
        previous = machine.current_state
        selected = rules.get((machine.current_state, tuple(tape.read() for tape in machine.tapes)))
        before = machine.step_count
        status = machine.step()
        if machine.step_count != before:
            frame = snapshot()
            frame["transition"] = _rule(selected[1], selected[0])
            frames.append(frame)
            if machine.current_state != previous:
                checkpoints.enter(machine.step_count, machine.current_state)
    return {"status": status, "reason": _reason(status), "frames": frames,
            "checkpoints": checkpoints.result(machine.step_count),
            "configuration": machine.get_configuration()}


def _simulate_recording(definition, machine, max_steps, setup=None):
    """Store rule indices instead of millions of duplicate tape windows.

    Initial tape contents and the rule applied at every step reproduce the exact
    history, including negative addresses, erasure, and head movement.
    """
    recording = {
        'blank': definition.blank, 'start': machine.current_state,
        'initial': [{'head': tape.head, 'cells': list(tape.cells.items())} for tape in machine.tapes],
        'rules': [_rule(rule, index) for index, rule in enumerate(definition.transitions)],
        'steps': [],
    }
    rules = {(rule.source, tuple(action[0] for action in rule.tapes)): index
             for index, rule in enumerate(definition.transitions)}
    checkpoints = _Checkpoints(setup)
    checkpoints.enter(0, machine.current_state)
    status = 'ACCEPT' if machine.current_state in machine.accept_states else (
        'REJECT' if machine.current_state in machine.reject_states else 'RUNNING')
    while status == 'RUNNING' and machine.step_count < max_steps:
        index = rules.get((machine.current_state, tuple(tape.read() for tape in machine.tapes)))
        previous = machine.current_state
        before = machine.step_count
        status = machine.step()
        if machine.step_count != before:
            recording['steps'].append(index)
            if machine.current_state != previous:
                checkpoints.enter(machine.step_count, machine.current_state)
    return {'status': status, 'reason': _reason(status), 'frames': [],
            'recording': recording, 'checkpoints': checkpoints.result(machine.step_count),
            'configuration': machine.get_configuration()}


def _path_checkpoints(setup, path):
    checkpoints = _Checkpoints(setup)
    checkpoints.scan(path)
    return checkpoints.result(path[-1]["step"])


def _simulate_nondeterministic(definition, inputs, max_steps, max_configurations=10000, *, setup=None):
    """Breadth-first search so any accepting computation is found first."""
    if setup is not None and inputs is not None:
        raise ValueError("Choose input strings or a tape setup, not both.")
    prepared = setup.build_tapes(definition) if setup is not None else None
    chosen = [""] * definition.tapes if prepared is not None else (inputs if inputs is not None else definition.inputs)
    if chosen is None:
        chosen = [""] * definition.tapes
    if len(chosen) != definition.tapes:
        raise ValueError(f"Expected {definition.tapes} input strings, one per tape.")
    for index, value in enumerate(chosen):
        if not isinstance(value, str) or any(symbol not in definition.input_alphabet for symbol in value):
            raise ValueError(f"Tape {index + 1}: input must use only the input alphabet.")

    def snapshot(state, tapes, step):
        rendered = []
        for tape in tapes:
            left, right = tape.head - 8, tape.head + 8
            rendered.append({"head": tape.head, "left": left,
                             "cells": [tape.cells.get(i, definition.blank) for i in range(left, right + 1)]})
        return {"state": state, "step": step, "tapes": rendered}

    moves = {"L": -1, "R": 1, "S": 0}
    tapes = prepared if prepared is not None else [Tape(definition.blank, text) for text in chosen]
    records = [{"state": definition.start, "tapes": tapes, "step": 0, "parent": None, "transition": None}]
    queue = deque([0])
    seen = set()
    leaf = 0
    exhausted = True

    def path_to(record_id):
        path = []
        while record_id is not None:
            record = records[record_id]
            frame = snapshot(record["state"], record["tapes"], record["step"])
            if record["transition"] is not None:
                frame["transition"] = record["transition"]
            path.append(frame)
            record_id = record["parent"]
        return list(reversed(path))

    while queue:
        record_id = queue.popleft()
        current = records[record_id]
        state, current_tapes, step_count = current["state"], current["tapes"], current["step"]
        leaf = record_id
        if state in definition.accept:
            path = path_to(record_id)
            last = path[-1]
            configuration = {"state": last["state"], "step": last["step"],
                             "tapes": [str(tape) for tape in current_tapes]}
            return {"status": "ACCEPT", "reason": _reason("ACCEPT", True), "frames": path,
                    "checkpoints": _path_checkpoints(setup, path), "configuration": configuration}
        if state in definition.reject:
            continue

        signature = (state, tuple((tape.head, tuple(sorted(tape.cells.items()))) for tape in current_tapes))
        if signature in seen:
            continue
        seen.add(signature)
        options = [(index, transition) for index, transition in enumerate(definition.transitions)
                   if transition.source == state
                   and tuple(tape.read() for tape in current_tapes)
                   == tuple(action[0] for action in transition.tapes)]
        if not options:
            continue
        if step_count >= max_steps:
            exhausted = False
            continue
        for index, transition in options:
            if len(transition.tapes) != definition.tapes:
                continue
            if len(records) >= max_configurations:
                exhausted = False
                break
            next_tapes = []
            for tape, (_read, symbol, direction) in zip(current_tapes, transition.tapes):
                clone = Tape(definition.blank)
                clone.cells = tape.cells.copy()
                clone.head = tape.head
                clone.write(symbol)
                clone.move(moves[direction])
                next_tapes.append(clone)
            records.append({"state": transition.to, "tapes": next_tapes,
                            "step": step_count + 1, "parent": record_id,
                            "transition": _rule(transition, index)})
            queue.append(len(records) - 1)

    chosen_leaf = records[leaf]
    status = "REJECT" if exhausted else "RUNNING"
    configuration = {"state": chosen_leaf["state"], "step": chosen_leaf["step"],
                     "tapes": [str(tape) for tape in chosen_leaf["tapes"]]}
    path = path_to(leaf)
    return {"status": status, "reason": _reason(status, True), "frames": path,
            "checkpoints": _path_checkpoints(setup, path), "configuration": configuration}
