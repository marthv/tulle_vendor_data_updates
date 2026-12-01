// Regenerates vendor_review_labels.json from the vendor-profile component's questions.js (the source of truth for
// question and option labels). Usage: node scripts/gen_vendor_review_labels.mjs <path to questions.js> > vendor_review_labels.json
import { pathToFileURL } from 'node:url';
const q = await import(pathToFileURL(process.argv[2]).href);
const out = {
  categories: q.CATEGORIES.map(c => ({
    key: c.key, title: c.title,
    questions: c.questions.map(x => ({ key: x.key, label: x.label, type: x.type, options: (x.options || []).map(o => ({ key: o.key, label: o.label })) })),
  })),
  knowledge: q.KNOWLEDGE_LEVELS.map(k => ({ key: k.key, label: k.label, sub: k.sub })),
  years: q.YEARS, weddings: q.WEDDINGS, guests: q.GUESTS, specialties: q.SPECIALTIES,
  pricing_bases: q.PRICING_BASES, business_categories: q.BUSINESS_CATEGORIES,
  source: 'components/vendor-profile/src/questions.js (tulletogether repo), generated 2026-12-01',
};
process.stdout.write(JSON.stringify(out, null, 1) + '\n');
