// Fails when Angular allows a newer TypeScript line than the one installed.
//
// Dependabot is told not to propose TypeScript majors or minors (.github/dependabot.yml), because
// Angular accepts only a narrow range and anything outside it breaks `npm ci`. This is what stops
// that rule being forgotten: when an Angular update widens the range, CI fails on that update until
// TypeScript is moved up by hand.
//
//   node scripts/check-typescript.mjs            run after `npm ci`, in frontend/
//   node scripts/check-typescript.mjs '<range>'  try another range in place of Angular's
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';

const read = (path) => JSON.parse(readFileSync(new URL(`../${path}`, import.meta.url), 'utf8'));
const parts = (version) => version.split('.').map(Number);
const newer = (a, b) => { // is a's major.minor.patch above b's
  const [x, y] = [parts(a), parts(b)];
  for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] > y[i];
  return false;
};

const range = process.argv[2] ?? read('node_modules/@angular/build/package.json').peerDependencies?.typescript;
if (!range) {
  console.error('::error::@angular/build no longer says which TypeScript it needs: update scripts/check-typescript.mjs.');
  process.exit(1);
}
const installed = read('node_modules/typescript/package.json').version;

// Every released version in the range (npm leaves pre-releases out): one comes back as a string.
let versions;
try {
  const out = execFileSync('npm', ['view', `typescript@${range}`, 'version', '--json'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
  versions = [JSON.parse(out || '[]')].flat();
} catch {
  versions = [];
}
if (!versions.length) {
  console.error(`::error::Could not find a released TypeScript in Angular's range "${range}" (none matches, or the npm registry did not answer).`);
  process.exit(1);
}
const newest = versions.reduce((best, v) => (newer(v, best) ? v : best));

const line = (version) => parts(version).slice(0, 2).join('.');
if (line(newest) !== line(installed) && newer(newest, installed)) {
  console.error(
    `::error::Angular now allows TypeScript ${line(newest)} (range "${range}"), and ${installed} is installed. ` +
      `In frontend/, run: npm install --save-dev typescript@~${newest}`,
  );
  process.exit(1);
}
console.log(`TypeScript ${installed} is on the newest line Angular allows ("${range}", newest ${newest}).`);
