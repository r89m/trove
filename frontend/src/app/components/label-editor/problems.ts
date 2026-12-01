import { HttpErrorResponse } from '@angular/common/http';
import { errorText } from '../../session';
import { El, describe } from './geometry';

const PROPERTY_NAMES: Record<string, string> = {
  x: 'X', y: 'Y', w: 'width', h: 'height', font_size: 'font size', line_height: 'line height',
  letter_spacing: 'letter spacing', hide_when_empty: '“hide when empty”', page_width_mm: 'page width',
  page_height_mm: 'page height', label_width_mm: 'label width', label_height_mm: 'label height',
};

/**
 * What went wrong with a save or preview, in words that fit beside the editor. A validation error
 * (422) names the element and property, e.g. "Element 3 (Name): font size: must be at most 200".
 */
export function problemText(e: unknown, elements: readonly El[]): string {
  if (!(e instanceof HttpErrorResponse) || e.status !== 422 || !Array.isArray(e.error?.detail)) return errorText(e);
  const lines = (e.error.detail as { loc?: unknown[]; msg?: string }[]).slice(0, 3).map((d) => {
    const loc = (d.loc ?? []).filter((p) => !['body', 'data', 'template', 'layout'].includes(String(p)));
    let where = '';
    if (loc[0] === 'elements' && typeof loc[1] === 'number') {
      const el = elements[loc[1]];
      where = `Element ${loc[1] + 1}${el ? ` (${describe(el)})` : ''}`;
      const prop = loc.slice(2).filter((p) => !['qr', 'text', 'box'].includes(String(p)) || loc.length === 3);
      if (prop.length) where += `: ${PROPERTY_NAMES[String(prop.at(-1))] ?? String(prop.at(-1))}`;
    } else if (loc.length) {
      where = PROPERTY_NAMES[String(loc.at(-1))] ?? String(loc.at(-1));
    }
    const msg = (d.msg ?? 'not valid').replace(/^Value error, /, '').replace('Input should be', 'must be');
    return where ? `${where}: ${msg}` : msg;
  });
  return lines.join(' · ');
}
