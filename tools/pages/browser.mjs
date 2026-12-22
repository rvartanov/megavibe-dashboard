// The browser that the checks of this folder run in: Chromium, or WebKit, the engine of Safari
// (and of every browser on an iPhone). PAGES_BROWSER=webkit asks for the second.
import { chromium, webkit } from "playwright";

export const name = process.env.PAGES_BROWSER || "chromium";
if (!["chromium", "webkit"].includes(name)) throw new Error(`PAGES_BROWSER is chromium or webkit, not ${name}`);

/** What every context needs: the certificate of serve.py is made up. */
export const TRUST = { ignoreHTTPSErrors: true };
/** For a check that answers requests itself: WebKit keeps those of a page with a service worker
 * from Playwright, so they would reach the server after all. Ours only does push. */
export const ANSWERED = { ...TRUST, serviceWorkers: "block" };

export const launch = () => (name === "webkit"
  ? webkit.launch()
  // A microphone that beeps once a second, and a browser that allows it without asking.
  : chromium.launch({
    args: [
      "--use-fake-device-for-media-stream",
      "--use-fake-ui-for-media-stream",
      "--ignore-certificate-errors", // also for the service worker, which TRUST does not reach
    ],
  }));

/** WebKit has no made-up microphone to switch on, so it gets a tone in place of one. All that
 * comes after it, the sound work of the page itself, is really done by the browser. */
export async function giveMicrophone(context) {
  if (name !== "webkit") return;
  await context.addInitScript(() => {
    if (!window.MediaDevices) return; // the empty page in between
    // On the prototype: WebKit may forget what is put on navigator.mediaDevices itself.
    MediaDevices.prototype.getUserMedia = async () => {
      const sound = new AudioContext();
      await sound.resume();
      const tone = new OscillatorNode(sound, { frequency: 440 });
      const out = new MediaStreamAudioDestinationNode(sound);
      tone.connect(out);
      tone.start();
      return out.stream;
    };
  });
}
