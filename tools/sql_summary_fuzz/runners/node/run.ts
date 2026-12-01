import { readFileSync, writeFileSync } from 'node:fs';
import { querySummary } from './summary.ts';

const cases = JSON.parse(readFileSync('/w/corpus.json', 'utf8')) as { q: string; s: string | null }[];
writeFileSync('/w/out.node.json', JSON.stringify(cases.map((c) => querySummary(c.q, c.s))));
