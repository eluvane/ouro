export const measurementSampleCount = 31;
const maxCallsPerSample = 128;
const targetBytesPerSample = 256 * 1024;

export function measurementCallsPerSample({ args, expected }) {
  const bytesPerCall = expected instanceof Uint8Array ? args[0].byteLength + expected.byteLength : 0;
  return bytesPerCall
    ? Math.min(maxCallsPerSample, Math.max(1, Math.floor(targetBytesPerSample / bytesPerCall)))
    : maxCallsPerSample;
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
