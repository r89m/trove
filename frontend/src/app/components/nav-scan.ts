import { HttpErrorResponse } from '@angular/common/http';
import { Component, inject, viewChild } from '@angular/core';
import { Router } from '@angular/router';
import { Api } from '../api/api';
import { lookUpCode } from '../api/functions';
import { errorText } from '../session';
import { QrScanner, ScannedLabel } from './qr-scanner';

/**
 * The navigation's "Scan": scanning a box's or a location's label (or typing its code) closes the
 * scanner and opens that page. A label of something that no longer exists is said over the camera,
 * which stays open. Created by App on first use, so the scanner is not part of the main bundle.
 */
@Component({
  selector: 'app-nav-scan',
  imports: [QrScanner],
  template: `
    <app-qr-scanner (scanned)="scanned($event)">
      <strong scanHeading>Scan a label</strong>
      <p class="muted">A box’s or a location’s label opens its page.</p>
    </app-qr-scanner>
  `,
})
export class NavScan {
  private api = inject(Api);
  private router = inject(Router);
  private scanner = viewChild.required(QrScanner);
  /** A label being looked up, so a second one read meanwhile does not open a page as well. */
  private busy = false;

  open() {
    this.scanner().open();
  }

  protected async scanned(label: ScannedLabel) {
    const scanner = this.scanner();
    if (this.busy) return;
    this.busy = true;
    try {
      // A typed code was looked up already, but a label's link may name something deleted since.
      const found = await this.api.invoke(lookUpCode, { code: label.code });
      if (!scanner.isOpen()) return; // closed while looking it up
      scanner.close();
      await this.router.navigate([found.type === 'box' ? '/box' : '/location', found.code]);
    } catch (e) {
      scanner.say(
        e instanceof HttpErrorResponse && e.status === 404 ? `Nothing has the code ${label.code}` : errorText(e),
        false,
      );
    } finally {
      this.busy = false;
    }
  }
}
