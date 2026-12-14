"""Typed starting tape setups stored separately from machine definitions."""

from mtm.tape import Tape
from pydantic import BaseModel, ConfigDict, Field, model_validator

from tm_builder.definition import DefinitionError, MachineDefinition, parse_yaml_model


class TapeSetup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    contents: str = Field(description="Tape symbols, in cell order; quote numeric strings.")
    origin: int = Field(default=0, description="Cell index of the first character in contents.")
    head: int = Field(default=0, description="Initial head cell index.")


class Checkpoint(BaseModel):
    """A named point of an execution that the viewer can jump to (for example a phase start)."""
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, description="Label shown in the viewer.")
    step: int | None = Field(default=None, ge=0, description="Stop after this many steps (0 is the initial configuration).")
    state: str | None = Field(default=None, description="Stop at the first time the machine enters this state.")
    visit: int = Field(default=1, ge=1, description="With state: stop at the n-th entry instead of the first.")

    @model_validator(mode="after")
    def _one_criterion(self):
        if (self.step is None) == (self.state is None):
            raise ValueError("Give exactly one of step or state.")
        if self.step is not None and self.visit != 1:
            raise ValueError("visit only applies with state.")
        return self


class InputDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tapes: list[TapeSetup] = Field(description="Tape setups in order. Omitted trailing tapes start blank.")
    checkpoints: list[Checkpoint] = Field(default_factory=list, description="Optional named stopping points, in any order.")

    def validate_machine(self, definition: MachineDefinition):
        if len(self.tapes) > definition.tapes:
            raise ValueError(f"Setup has {len(self.tapes)} tapes; machine has {definition.tapes}.")
        for index, setup in enumerate(self.tapes):
            if any(symbol not in definition.tape_alphabet for symbol in setup.contents):
                raise ValueError(f"Tape {index + 1}: contents must use only the tape alphabet.")
        for checkpoint in self.checkpoints:
            if checkpoint.state is not None and checkpoint.state not in definition.states:
                raise ValueError(f"Checkpoint {checkpoint.name!r}: {checkpoint.state!r} is not a machine state.")

    def build_tapes(self, definition: MachineDefinition) -> list[Tape]:
        self.validate_machine(definition)
        tapes = []
        for setup in self.tapes:
            tape = Tape(definition.blank)
            tape.cells = {setup.origin + i: symbol for i, symbol in enumerate(setup.contents)}
            tape.head = setup.head
            tapes.append(tape)
        return tapes + [Tape(definition.blank) for _ in range(definition.tapes - len(tapes))]


def parse_inputs(source: str, definition: MachineDefinition | None = None) -> InputDefinition:
    setup, diagnostic = parse_yaml_model(source, InputDefinition)
    if definition is not None:
        issues = []
        if len(setup.tapes) > definition.tapes:
            issues.append(diagnostic(f"Setup has {len(setup.tapes)} tapes; machine has {definition.tapes}.", ("tapes",)))
        for index, tape in enumerate(setup.tapes):
            if any(symbol not in definition.tape_alphabet for symbol in tape.contents):
                issues.append(diagnostic("Contents must use only the tape alphabet.", ("tapes", index, "contents")))
        for index, checkpoint in enumerate(setup.checkpoints):
            if checkpoint.state is not None and checkpoint.state not in definition.states:
                issues.append(diagnostic(f"Checkpoint state {checkpoint.state!r} is not a machine state.", ("checkpoints", index, "state")))
        if issues:
            raise DefinitionError(issues)
    return setup
