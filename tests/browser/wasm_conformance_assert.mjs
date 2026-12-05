export function requireCondition(condition, subject) {
  if (!condition) throw new Error(subject);
}

export function equal(actual, expected, subject) {
  requireCondition(Object.is(actual, expected),
    `${subject}: expected ${String(expected)}, got ${String(actual)}`);
}

export function equalSequence(actual, expected, subject) {
  equal(actual.length, expected.length, `${subject} length`);
  for (let index = 0; index < expected.length; ++index) {
    equal(actual[index], expected[index], `${subject} entry ${index}`);
  }
}
