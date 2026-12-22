// The sums of a spoken turn, without a browser: the form MVD wants (16-bit samples), and when a
// turn is over. A silence ends the recording; it never sends anything (ADR 0022 decision 3).

/** Samples between -1 and 1 as 16-bit little-endian, the lowest byte first on every machine. */
export function pcm16(samples) {
  const view = new DataView(new ArrayBuffer(samples.length * 2));
  for (let i = 0; i < samples.length; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i] || 0));
    view.setInt16(i * 2, Math.round(s < 0 ? s * 0x8000 : s * 0x7fff), true);
  }
  return view.buffer;
}

/** How loud a piece of sound is: 0 is silence, 1 the loudest there is. */
export function loudness(samples) {
  if (!samples.length) return 0;
  let sum = 0;
  for (const s of samples) sum += s * s;
  return Math.sqrt(sum / samples.length);
}

const LOUD = 0.012;
const QUIET_AFTER_WORDS = 2.5;
const NOBODY = 8;

/** Follows a recording: tell it each piece (its loudness and length in seconds) and it says why
 * the recording ends now: "silence" after words, "nothing" when nobody spoke, "full" at the
 * longest turn, or "" to go on. */
export function follow(longest) {
  let length = 0;
  let quiet = 0;
  let words = false;
  return (level, seconds) => {
    length += seconds;
    if (level >= LOUD) {
      words = true;
      quiet = 0;
    } else {
      quiet += seconds;
    }
    if (length >= longest) return words ? "full" : "nothing";
    if (words && quiet >= QUIET_AFTER_WORDS) return "silence";
    if (!words && quiet >= NOBODY) return "nothing";
    return "";
  };
}

/** What was typed with the spoken words put in at the cursor, and where the cursor goes. */
export function putIn(value, start, end, words) {
  const before = value.slice(0, start);
  const after = value.slice(end);
  const left = before && !/\s$/.test(before) ? " " : "";
  const right = after && !/^\s/.test(after) ? " " : "";
  const text = `${before}${left}${words}`;
  return { value: `${text}${right}${after}`, cursor: text.length };
}
