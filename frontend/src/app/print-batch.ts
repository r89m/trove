import { Injectable, computed, effect, inject, signal, untracked } from '@angular/core';
import { Api } from './api/api';
import {
  addToLabelBatch, changeLabelBatchEntry, clearLabelBatch, getLabelBatch, removeFromLabelBatch, removeSeveralFromLabelBatch, restoreLabelBatch,
} from './api/functions';
import { BatchEntryIn, BatchEntryOut, LabelBatchOut } from './api/models';
import { Session, errorText } from './session';

/** A box or location to add, with the template to print it with (null: the one it would print with now). */
export type BatchThing = BatchEntryIn;

/** How long the tray offers "Undo" after clearing. The Labels page offers to restore for much longer. */
const UNDO_MS = 20_000;
/** While the page is showing, the batch is fetched again this often: it may have changed on another device. */
const POLL_MS = 7_000;

/** Address of the batch PDF: all of it, or the sheets of one stock size (e.g. "100x150"). */
export function batchPdfUrl(stock?: string): string {
  return stock ? `/api/label-batch.pdf?${new URLSearchParams({ stock })}` : '/api/label-batch.pdf';
}

/** "100x150" as people write it: "100 × 150 mm". */
export function stockText(stock: string): string {
  return stock.replace('x', ' × ') + ' mm';
}

export function plural(n: number, one: string, many = one + 's'): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * The signed-in user's print batch: labels collected from anywhere in the app to print together.
 * Kept on the server, so it survives reloads and follows the user between devices.
 */
@Injectable({ providedIn: 'root' })
export class PrintBatch {
  private api = inject(Api);
  private session = inject(Session);
  readonly state = signal<LabelBatchOut | null>(null);
  readonly error = signal('');
  readonly busy = signal(false);
  /** Set by Clear, for the tray's Undo: until when it is offered, and how many labels it would bring back. */
  readonly justCleared = signal<{ labels: number; until: number } | null>(null);
  /** Goes up each time the batch PDF is opened, so pages showing print status can reload it. */
  readonly printed = signal(0);
  /** The tray asks "Did they print?" after Print, until answered or the batch changes. */
  readonly askAfterPrint = signal(false);

  readonly entries = computed(() => this.state()?.entries ?? []);
  readonly count = computed(() => this.state()?.labels ?? 0);
  /** Goes up with every change made here, so a fetch that was under way during one is dropped. */
  private changes = 0;
  private undoTimer: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    // Loaded on signing in, emptied on signing out.
    effect(() => {
      const signedIn = !!this.session.state()?.authenticated;
      untracked(() => (signedIn ? this.load() : this.state.set(null)));
    });
    // Kept in step with other devices: fetched again on coming back to the page, and every few seconds while it shows.
    const refresh = () => {
      if (document.visibilityState === 'visible' && this.state() && !this.busy()) this.load();
    };
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    setInterval(refresh, POLL_MS);
  }

  async load() {
    if (this.loading) return;
    this.loading = true;
    const changes = this.changes;
    try {
      const fresh = await this.api.invoke(getLabelBatch);
      // Dropped if something was changed here meanwhile (that answer is newer), and left alone if nothing differs.
      if (changes === this.changes && JSON.stringify(fresh) !== JSON.stringify(this.state())) this.state.set(fresh);
    } catch {
      // Not signed in any more, or offline: the tray just stays as it was.
    } finally {
      this.loading = false;
    }
  }
  private loading = false;

  /** The entries for one box or location; with `template`, only those printing with it. */
  entriesFor(type: BatchThing['type'], code: string, template?: string | null): BatchEntryOut[] {
    code = code.toUpperCase();
    return this.entries().filter((e) => e.type === type && e.code === code && (!template || e.template === template));
  }

  /** Whether each thing is in the batch: with its template when one is given, else with any. */
  contains(thing: BatchThing): boolean {
    return this.entriesFor(thing.type, thing.code, thing.template).length > 0;
  }

  add(things: BatchThing[]) {
    if (!things.length) return Promise.resolve();
    return this.run(() => this.api.invoke(addToLabelBatch, { body: { entries: things } }));
  }

  /** Takes the things out again: the entries with their template, or every entry for them when it is null. */
  removeThings(things: BatchThing[]) {
    const ids = things.flatMap((t) => this.entriesFor(t.type, t.code, t.template).map((e) => e.id));
    return this.removeIds(ids);
  }

  removeIds(ids: number[]) {
    if (!ids.length) return Promise.resolve();
    if (ids.length === 1) return this.run(() => this.api.invoke(removeFromLabelBatch, { entry_id: ids[0] }));
    return this.run(() => this.api.invoke(removeSeveralFromLabelBatch, { body: { ids } }));
  }

  change(entry_id: number, template: string) {
    return this.run(() => this.api.invoke(changeLabelBatchEntry, { entry_id, body: { template } }));
  }

  async clear() {
    const labels = this.count();
    await this.run(() => this.api.invoke(clearLabelBatch));
    if (this.error()) return;
    clearTimeout(this.undoTimer);
    this.justCleared.set({ labels, until: Date.now() + UNDO_MS });
    this.undoTimer = setTimeout(() => this.justCleared.set(null), UNDO_MS);
  }

  async restore() {
    await this.run(() => this.api.invoke(restoreLabelBatch));
    if (!this.error()) this.forgetUndo();
  }

  forgetUndo() {
    clearTimeout(this.undoTimer);
    this.justCleared.set(null);
  }

  /** Opens the PDF in a new tab, where the browser's own viewer prints it. Opening it records the labels as printed. */
  print(stock?: string) {
    window.open(batchPdfUrl(stock), '_blank', 'noopener');
    this.askAfterPrint.set(true);
    // The PDF is fetched by the new tab; give it a moment before pages reload their print status.
    setTimeout(() => this.printed.update((n) => n + 1), 2500);
  }

  private async run(call: () => Promise<LabelBatchOut>) {
    this.busy.set(true);
    this.changes++;
    try {
      this.state.set(await call());
      this.changes++;
      this.error.set('');
      this.askAfterPrint.set(false);
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.busy.set(false);
    }
  }
}

/** Calls `reload` each time the print batch is printed from now on, e.g. to show new print status. Call it in a constructor. */
export function onBatchPrinted(reload: () => void) {
  const printed = inject(PrintBatch).printed;
  let seen = untracked(printed);
  effect(() => {
    const n = printed();
    if (n === seen) return;
    seen = n;
    untracked(reload);
  });
}
