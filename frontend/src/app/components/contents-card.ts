import { Component, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api/api';
import { addItem, addLocationItem, deleteItem } from '../api/functions';
import { ItemOut } from '../api/models';
import { errorText } from '../session';

/** What holds a contents list or photos: a box, or a fixed drawer or shelf. */
export interface Owner {
  type: 'box' | 'location';
  code: string;
}

/**
 * The contents list of a box or location, with adding and removing. Emits `changed` after each edit.
 * Anything placed inside the element goes at the foot of the card.
 */
@Component({
  selector: 'app-contents-card',
  imports: [FormsModule],
  template: `
    <div class="card">
      <h2>Contents</h2>
      @if (error()) {
        <p class="error">{{ error() }}</p>
      }
      <ul class="plain">
        @for (i of items(); track i.id) {
          <li>
            <span class="grow">{{ i.name }} @if (i.quantity > 1) { <span class="muted">×{{ i.quantity }}</span> }</span>
            <button class="link danger" (click)="remove(i.id)">Remove</button>
          </li>
        }
      </ul>
      <form class="row" (ngSubmit)="add()">
        <input class="grow" name="item" [(ngModel)]="itemName" placeholder="Add an item, e.g. scissors" />
        <button [disabled]="!itemName.trim()">Add</button>
      </form>
      <ng-content />
    </div>
  `,
  styles: `form.row { margin-top: 8px; }`,
})
export class ContentsCard {
  private api = inject(Api);
  readonly owner = input.required<Owner>();
  readonly items = input.required<ItemOut[]>();
  readonly changed = output();
  protected error = signal('');
  protected itemName = '';

  private async run(action: () => Promise<unknown>) {
    try {
      await action();
      this.error.set('');
      this.changed.emit();
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  add() {
    const name = this.itemName.trim();
    if (!name) return;
    const { type, code } = this.owner();
    this.run(async () => {
      if (type === 'box') await this.api.invoke(addItem, { code, body: { name } });
      else await this.api.invoke(addLocationItem, { code, body: { name } });
      this.itemName = '';
    });
  }

  remove(item_id: number) {
    this.run(() => this.api.invoke(deleteItem, { item_id }));
  }
}
