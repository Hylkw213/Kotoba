// Windowed normalized cross-correlation: given a short reference window
// (from the ffmpeg atempo output, treated as ground truth for "where did
// the audio event land after stretching") and a candidate signal (the JS
// stretcher's output), finds the lag (in samples) that best aligns the
// candidate to the reference window, searching +/- `searchSamples`.
//
// This directly answers "how far apart are corresponding audio events" --
// a lag of 0 means perfect alignment at that point in the chunk; a growing
// lag from start->middle->end means the two outputs are diverging in time,
// which is exactly what would desync word highlighting.

function pearsonAt(ref, cand, candOffset) {
  const n = ref.length;
  let sr = 0, sc = 0;
  for (let i = 0; i < n; i++) {
    sr += ref[i];
    sc += cand[candOffset + i];
  }
  const mr = sr / n, mc = sc / n;
  let num = 0, dr = 0, dc = 0;
  for (let i = 0; i < n; i++) {
    const a = ref[i] - mr;
    const b = cand[candOffset + i] - mc;
    num += a * b;
    dr += a * a;
    dc += b * b;
  }
  const denom = Math.sqrt(dr * dc);
  if (denom < 1e-9) return 0; // silence -- no signal to correlate
  return num / denom;
}

/**
 * @param {Float32Array} refSignal   ffmpeg-stretched signal (ground truth)
 * @param {Float32Array} candSignal  JS-stretched signal
 * @param {number} centerSample      sample index in refSignal to probe
 * @param {number} windowSamples     window length for the correlation
 * @param {number} searchSamples     +/- search range in candSignal, in samples
 * @returns {{lagSamples: number, correlation: number} | null}
 */
export function bestLag(refSignal, candSignal, centerSample, windowSamples, searchSamples) {
  const halfWin = windowSamples >> 1;
  const refStart = centerSample - halfWin;
  if (refStart < 0 || refStart + windowSamples > refSignal.length) return null;
  const ref = refSignal.subarray(refStart, refStart + windowSamples);

  let best = -Infinity;
  let bestLagSamples = 0;
  for (let lag = -searchSamples; lag <= searchSamples; lag++) {
    const candOffset = refStart + lag;
    if (candOffset < 0 || candOffset + windowSamples > candSignal.length) continue;
    const corr = pearsonAt(ref, candSignal, candOffset);
    if (corr > best) {
      best = corr;
      bestLagSamples = lag;
    }
  }
  if (best === -Infinity) return null;
  return { lagSamples: bestLagSamples, correlation: best };
}
