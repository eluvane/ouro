export const measurementSampleCount = 31;

export function measurementCallsPerSample({ args, expected }) {
  const bytesPerCall = expected instanceof Uint8Array ? args[0].byteLength + expected.byteLength : 0;
  return bytesPerCall ? Math.min(128, Math.max(1, Math.floor(256 * 1024 / bytesPerCall))) : 128;
}

export function summarizeSamples(samples) {
  const count = samples.length;
  if (count === 0) throw new RangeError("expected at least one measurement sample");
  const ranked = [...samples].sort((left, right) => left - right);
  return {
    samples,
    min: ranked[0],
    median: (ranked[Math.floor((count - 1) / 2)] + ranked[Math.floor(count / 2)]) / 2,
    p95: ranked[Math.ceil(0.95 * count) - 1],
    max: ranked.at(-1),
  };
}
