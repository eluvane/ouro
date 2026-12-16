"""Read normalized law observations from a successful checked-program snapshot."""

from pathlib import Path

from ourosmith.surface.run import checked_program_snapshot


def _encoded_name(name: str) -> str:
    codes = name.encode("utf-8")
    return f"{len(codes)} " + "".join(f"{code} " for code in codes)


class _Reader:
    def __init__(self, snapshot: str, position: int, list_name: str, nat_name: str):
        self.snapshot = snapshot
        self.position = position
        list_family = _encoded_name(list_name)
        nat_family = _encoded_name(nat_name)
        list_type = "4 7 " + list_family
        self.nat_type = "7 " + nat_family
        self.nat_list_type = list_type + self.nat_type
        self.table_type = list_type + self.nat_list_type
        self.nil = "4 8 " + list_family + "0 1 "
        self.cons = "4 4 4 8 " + list_family + "1 1 "
        self.zero = "8 " + nat_family + "0 0 "
        self.succ = "4 8 " + nat_family + "1 0 "

    def take(self, encoded: str) -> bool:
        if not self.snapshot.startswith(encoded, self.position):
            return False
        self.position += len(encoded)
        return True

    def expect(self, encoded: str, expected: str) -> None:
        if not self.take(encoded):
            raise ValueError(f"expected {expected} at snapshot offset {self.position}")

    def list_item(self, element_type: str) -> bool:
        cons = self.take(self.cons)
        if not cons:
            self.expect(self.nil, "List constructor Nil or Cons")
        self.expect(element_type, "List element type")
        return cons

    def nat(self) -> int:
        value = 0
        while self.take(self.succ):
            value += 1
        self.expect(self.zero, "Nat constructor Z or S")
        return value

    def table(self, samples: int) -> tuple[tuple[int, ...], ...]:
        row = []
        while self.list_item(self.nat_list_type):
            if len(row) == samples:
                raise ValueError(f"more than {samples} samples")
            sample = []
            while self.list_item(self.nat_type):
                sample.append(self.nat())
            row.append(tuple(sample))
        if len(row) != samples:
            raise ValueError(f"expected {samples} samples, found {len(row)}")
        return tuple(row)


def read_rows(path: Path, names: list[str], samples: int,
              scoped: tuple[str, str] | None = None) -> list[tuple[tuple[int, ...], ...]]:
    if samples < 0 or len(set(names)) != len(names) or any(not name for name in names):
        raise ValueError("invalid observation names or sample count")
    try:
        snapshot = checked_program_snapshot(path)
    except OSError as error:
        raise ValueError(f"cannot read checked-program snapshot {path}: {error}") from error

    start = snapshot.index("\n") + 1
    delimiter = snapshot.index(" ", start)
    remaining = int(snapshot[start:delimiter]) - len(names)
    if remaining < 1:
        raise ValueError("expected environment entries in addition to the observations")
    reader = _Reader(snapshot, delimiter + 1, "List", "Nat")
    if scoped is not None and names:
        first = "0 " + _encoded_name(names[-1]) + reader.table_type
        if not snapshot.startswith(first, reader.position):
            reader = _Reader(snapshot, delimiter + 1, *scoped)
    emission_end = len(snapshot) - 1
    rows = []
    for name in reversed(names):
        encoded_name = _encoded_name(name)
        try:
            reader.expect("0 " + encoded_name, f"definition {name}")
            reader.expect(reader.table_type + "1 ", "List (List Nat) with a body")
            body_start = reader.position
            rows.append(reader.table(samples))
        except ValueError as error:
            raise ValueError(f"observation {name}: {error}") from error

        # The last static declarations also end the emission list in source order.
        # Both entries carry the same normalized body after materialize_static_emissions.
        emission = encoded_name + snapshot[body_start:reader.position]
        emission_start = emission_end - len(emission)
        if (emission_start <= reader.position or snapshot[emission_start - 1] != " "
                or not snapshot.endswith(emission, emission_start, emission_end)):
            raise ValueError(f"missing or inconsistent emitted observation {name}")
        emission_end = emission_start

    # Even an unnamed entry with no body needs five tokens. One more token
    # carries the emission count between the environment and the emitted bodies.
    if (not snapshot.startswith(("0 ", "1 ", "2 ", "3 "), reader.position, emission_end)
            or snapshot.count(" ", reader.position, emission_end) < 5 * remaining + 1):
        raise ValueError("missing environment entries after the observations")
    rows.reverse()
    return rows
