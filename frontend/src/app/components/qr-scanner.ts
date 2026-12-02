import { Component, DestroyRef, ElementRef, inject, output, signal, viewChild } from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';
import { Api } from '../api/api';
import { lookUpCode } from '../api/functions';
import { errorText } from '../session';

/** A box's or location's label, read from its QR code or typed in. */
export interface ScannedLabel {
  type: 'box' | 'location';
  code: string;
}

/**
 * The thing a label's QR code points at. Labels hold a link such as https://storage.example.com/box/K7M2Q;
 * any host is accepted, since labels printed under an old address still name the right thing.
 */
export function parseLabel(text: string): ScannedLabel | null {
  let url: URL;
  try {
    url = new URL(text.trim());
  } catch {
    return null;
  }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') return null;
  const match = /(?:^|\/)(box|location)\/([a-z0-9]{4,8})\/?$/i.exec(url.pathname);
  return match ? { type: match[1].toLowerCase() as ScannedLabel['type'], code: match[2].toUpperCase() } : null;
}

/** How long the same label is ignored after it was last seen, so holding the camera on it reads it once. */
const REPEAT_MS = 2000;
/** Time between decodes (about 9 a second), counted from the start of the last one. */
const FRAME_MS = 110;
/** How long a scan's message stays over the camera. */
const MESSAGE_MS = 3000;

interface Decoder {
  kind: 'native' | 'zxing';
  decode(canvas: HTMLCanvasElement, context: CanvasRenderingContext2D): Promise<string[]>;
}

interface NativeDetector {
  detect(source: HTMLCanvasElement): Promise<{ rawValue: string }[]>;
}
interface NativeDetectorClass {
  new (options: { formats: string[] }): NativeDetector;
  getSupportedFormats(): Promise<string[]>;
}

/**
 * The browser's own BarcodeDetector where it reads QR codes (Chrome on Android and macOS), otherwise
 * ZXing-C++ compiled to WebAssembly (iOS Safari, Firefox). Its ~1 MB WebAssembly file is served by the
 * app itself (copied to /zxing/ at build time) and only fetched the first time this runs.
 */
async function makeDecoder(): Promise<Decoder> {
  const Native = (globalThis as { BarcodeDetector?: NativeDetectorClass }).BarcodeDetector;
  if (Native) {
    try {
      if ((await Native.getSupportedFormats()).includes('qr_code')) {
        const detector = new Native({ formats: ['qr_code'] });
        return { kind: 'native', decode: async (canvas) => (await detector.detect(canvas)).map((b) => b.rawValue) };
      }
    } catch {
      // Fall through to ZXing.
    }
  }
  const zxing = await import('zxing-wasm/reader');
  await zxing.prepareZXingModule({
    overrides: {
      locateFile: (path: string, prefix: string) =>
        path.endsWith('.wasm') ? new URL(`zxing/${path}`, document.baseURI).href : prefix + path,
    },
    fireImmediately: true,
  });
  return {
    kind: 'zxing',
    decode: async (canvas, context) => {
      const image = context.getImageData(0, 0, canvas.width, canvas.height);
      const results = await zxing.readBarcodes(image, { formats: ['QRCode'], tryHarder: true, maxNumberOfSymbols: 2 });
      return results.filter((r) => r.isValid).map((r) => r.text);
    },
  };
}

/** Why the camera could not start, in words someone holding a phone can act on. */
function cameraProblem(e: unknown): string {
  const name = e instanceof DOMException ? e.name : '';
  switch (name) {
    case 'NotAllowedError':
    case 'SecurityError':
      return 'Camera access was refused. Allow the camera for this site in the browser’s settings, or type the code below.';
    case 'NotFoundError':
    case 'OverconstrainedError':
      return 'No camera was found. Type the code below instead.';
    case 'NotReadableError':
    case 'AbortError':
      return 'The camera is busy, perhaps in another app. Close that and try again, or type the code below.';
    default:
      return 'The camera could not be started. Type the code below instead.';
  }
}

/**
 * A full-screen dialog showing the rear camera, reading QR labels until it is closed. Each label of
 * this app is emitted as `scanned` (once while it stays in view); anything else gets a brief notice. A
 * code can also be typed in, which is looked up and emitted the same way. The page using it decides what
 * a scan does and reports back with `say`. Heading and body are projected: `[scanHeading]` above the
 * camera, everything else below it.
 */
@Component({
  selector: 'app-qr-scanner',
  template: `
    <dialog #dialog class="scanner" [attr.data-decoder]="decoderKind()" (close)="stop(); closed.emit()">
      <div class="top">
        <div class="heading"><ng-content select="[scanHeading]" /></div>
        <button class="primary" (click)="close()">Done</button>
      </div>
      <div class="view">
        <video #video playsinline muted autoplay disablepictureinpicture></video>
        @if (problem()) {
          <p class="note bad">{{ problem() }}</p>
        } @else if (!live()) {
          <p class="note">Starting the camera…</p>
        } @else {
          <div class="aim" aria-hidden="true"></div>
        }
        @if (torch()) {
          <button class="torch" [class.on]="torchOn()" (click)="toggleTorch()">{{ torchOn() ? 'Light off' : 'Light' }}</button>
        }
        <div class="flash" role="status">
          @if (message(); as m) {
            <span [class.bad]="!m.ok">{{ m.ok ? '✓' : '✕' }} {{ m.text }}</span>
          }
        </div>
      </div>
      <form class="manual" (submit)="typed($event, code)">
        <input #code name="code" autocomplete="off" autocapitalize="characters" spellcheck="false" maxlength="80"
          placeholder="or type the code, e.g. K7M2Q" aria-label="Code from the label" />
        <button [disabled]="looking()">Go</button>
      </form>
      <div class="body"><ng-content /></div>
    </dialog>
  `,
  styles: `
    :host { display: contents; }
    dialog.scanner {
      width: 100vw; height: 100dvh; max-width: none; max-height: none; margin: 0; padding: 0; border: 0;
      background: var(--card); color: var(--text); overscroll-behavior: contain;
    }
    dialog.scanner[open] { display: flex; flex-direction: column; }
    dialog.scanner::backdrop { background: rgb(0 0 0 / .6); }
    @media (min-width: 700px) {
      dialog.scanner { width: 640px; height: auto; max-height: calc(100dvh - 32px); margin: 16px auto auto; border: 1px solid var(--line); border-radius: 12px; }
    }
    .top { display: flex; gap: 8px; align-items: center; padding: 8px 10px; }
    .heading { flex: 1; min-width: 0; overflow-wrap: anywhere; }
    .view { position: relative; flex: none; background: #000; aspect-ratio: 4 / 3; max-height: 44dvh; width: 100%; overflow: hidden; }
    video { width: 100%; height: 100%; object-fit: cover; display: block; }
    .note { position: absolute; inset: 0; margin: 0; padding: 16px; display: grid; place-items: center; text-align: center; color: #fff; }
    .note.bad { background: #222; }
    .aim { position: absolute; inset: 14% 24%; border: 3px solid rgb(255 255 255 / .8); border-radius: 12px; box-shadow: 0 0 0 999px rgb(0 0 0 / .2); }
    .torch { position: absolute; top: 8px; right: 8px; padding: 6px 10px; background: rgb(0 0 0 / .55); color: #fff; border-color: transparent; }
    .torch.on { background: #fff; color: #000; }
    .flash { position: absolute; left: 8px; right: 8px; bottom: 8px; display: flex; justify-content: center; pointer-events: none; }
    .flash span {
      padding: 8px 12px; border-radius: 8px; background: var(--accent); color: var(--accent-text); font-weight: 600;
      overflow-wrap: anywhere; animation: pop .25s ease-out;
    }
    .flash span.bad { background: var(--danger); color: #fff; }
    @keyframes pop { from { transform: scale(.85); opacity: 0; } }
    .manual { display: flex; gap: 8px; padding: 10px; }
    .manual input { flex: 1; min-width: 0; text-transform: uppercase; }
    .manual input::placeholder { text-transform: none; }
    .body { flex: 1; overflow-y: auto; padding: 0 10px 16px; min-height: 0; }
  `,
})
export class QrScanner {
  private api = inject(Api);
  readonly scanned = output<ScannedLabel>();
  readonly closed = output();

  private dialog = viewChild.required<ElementRef<HTMLDialogElement>>('dialog');
  private video = viewChild.required<ElementRef<HTMLVideoElement>>('video');
  protected problem = signal('');
  protected live = signal(false);
  protected torch = signal(false);
  protected torchOn = signal(false);
  protected looking = signal(false);
  protected message = signal<{ text: string; ok: boolean } | null>(null);
  /** Which decoder read the last frames, for tests and for working out problems: "native" or "zxing". */
  protected decoderKind = signal<Decoder['kind'] | null>(null);

  private decoder: Promise<Decoder> | null = null;
  private stream: MediaStream | null = null;
  private canvas = document.createElement('canvas');
  private context = this.canvas.getContext('2d', { willReadFrequently: true })!;
  /** Bumped on every start and stop, so a camera or loop from an earlier opening stops itself. */
  private run = 0;
  private last = { key: '', seen: 0 };
  private messageTimer: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    // The camera is off while the page is hidden (another app, the phone locked) and back on return.
    const visibility = () => {
      if (!this.isOpen()) return;
      if (document.hidden) this.stop();
      else this.start();
    };
    document.addEventListener('visibilitychange', visibility);
    inject(DestroyRef).onDestroy(() => {
      document.removeEventListener('visibilitychange', visibility);
      this.stop();
      clearTimeout(this.messageTimer);
    });
  }

  isOpen() {
    return this.dialog().nativeElement.open;
  }

  open() {
    if (this.isOpen()) return;
    this.message.set(null);
    this.last = { key: '', seen: 0 };
    this.dialog().nativeElement.showModal();
    this.start();
  }

  close() {
    this.dialog().nativeElement.close();
  }

  /** Shows the outcome of a scan over the camera for a few seconds. */
  say(text: string, ok = true) {
    clearTimeout(this.messageTimer);
    this.message.set({ text, ok });
    this.messageTimer = setTimeout(() => this.message.set(null), MESSAGE_MS);
  }

  private async start() {
    const run = ++this.run;
    this.problem.set('');
    this.live.set(false);
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      this.problem.set(
        'The camera only works when the app is opened over HTTPS (or on this computer as localhost). Type the code below instead.',
      );
      return;
    }
    this.decoder ??= makeDecoder();
    this.decoder.catch(() => (this.decoder = null)); // try again next time
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1920 }, height: { ideal: 1080 } },
      });
    } catch (e) {
      if (run === this.run) this.problem.set(cameraProblem(e));
      return;
    }
    if (run !== this.run) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    this.stream = stream;
    const video = this.video().nativeElement;
    video.srcObject = stream;
    video.play().catch(() => {}); // autoplay covers it; a refused play() only means the user must tap
    const track = stream.getVideoTracks()[0];
    const capabilities = (track?.getCapabilities?.() ?? {}) as { torch?: boolean };
    this.torch.set(!!capabilities.torch);
    this.torchOn.set(false);
    let decoder: Decoder;
    try {
      decoder = await this.decoder!;
    } catch {
      if (run === this.run) this.problem.set('The QR reader could not be loaded. Check the connection, or type the code below.');
      return;
    }
    if (run !== this.run) return;
    this.decoderKind.set(decoder.kind);
    this.live.set(true);
    this.loop(run, decoder);
  }

  /** Turns the camera off; `video.srcObject` goes too, so no frame lingers on screen. */
  stop() {
    this.run++;
    this.live.set(false);
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    const video = this.video().nativeElement;
    video.srcObject = null;
  }

  /** Reads frames one after another until stopped, each decode finished before the next starts. */
  private async loop(run: number, decoder: Decoder) {
    const video = this.video().nativeElement;
    while (run === this.run) {
      const started = performance.now();
      if (video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA && video.videoWidth) {
        if (this.canvas.width !== video.videoWidth || this.canvas.height !== video.videoHeight) {
          this.canvas.width = video.videoWidth;
          this.canvas.height = video.videoHeight;
        }
        this.context.drawImage(video, 0, 0);
        try {
          const texts = await decoder.decode(this.canvas, this.context);
          if (run === this.run) texts.forEach((t) => this.read(t));
        } catch {
          // A frame that cannot be read is just skipped.
        }
      }
      await new Promise((r) => setTimeout(r, Math.max(20, FRAME_MS - (performance.now() - started))));
    }
  }

  private read(text: string) {
    const label = parseLabel(text);
    const key = label ? `${label.type}/${label.code}` : `other/${text}`;
    const now = Date.now();
    const repeat = key === this.last.key && now - this.last.seen < REPEAT_MS;
    this.last = { key, seen: now };
    if (repeat) return;
    if (!label) {
      this.say('Not one of this app’s labels', false);
      return;
    }
    navigator.vibrate?.(60);
    this.scanned.emit(label);
  }

  protected async typed(event: Event, input: HTMLInputElement) {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || this.looking()) return;
    // A whole link pasted in works like a scan.
    const label = parseLabel(text);
    if (label) {
      input.value = '';
      this.scanned.emit(label);
      return;
    }
    const code = text.toUpperCase();
    if (!/^[A-Z0-9]{5}$/.test(code)) {
      this.say('A code is the 5 letters and numbers printed on the label', false);
      return;
    }
    this.looking.set(true);
    try {
      const found = await this.api.invoke(lookUpCode, { code });
      input.value = '';
      this.scanned.emit({ type: found.type, code: found.code });
    } catch (e) {
      this.say(e instanceof HttpErrorResponse && e.status === 404 ? `Nothing has the code ${code}` : errorText(e), false);
    } finally {
      this.looking.set(false);
    }
  }

  protected async toggleTorch() {
    const track = this.stream?.getVideoTracks()[0];
    if (!track) return;
    const on = !this.torchOn();
    try {
      await track.applyConstraints({ advanced: [{ torch: on } as MediaTrackConstraintSet] });
      this.torchOn.set(on);
    } catch {
      this.torch.set(false);
    }
  }
}
