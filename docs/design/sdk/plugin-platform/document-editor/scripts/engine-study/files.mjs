import { readFileSync } from 'node:fs';
const C='/home/user/clio-agent/tests/fixtures/documents/corpus/';
export const FILES={
 docx:['/tmp/claude-0/s/916673350983/scratchpad/films/word-1/workspace/mauna_loa_co2_decadal_report.docx','data-plan-template.docx','fragment-sheet.docx','mark-scheme.docx','public-data-license.docx'],
 pptx:['/home/user/films/2/mauna-loa/mauna-loa-co2-talk.pptx','/home/user/films/2b/mauna-loa/mauna_loa_co2_talk.pptx','drying-model-figure.pptx','lean-sectors-pt.pptx'],
 xlsx:['drivers-by-age.xlsx','fuel-gallons-chart.xlsx','fuel-tax-history.xlsx','fuel-tax-rates.xlsx','road-finance.xlsx','trust-fund-chart.xlsx','vehicle-miles.xlsx','vehicle-registrations.xlsx','carbon-adsorber.xlsm','flares.xlsm']};
export const path=f=>f.startsWith('/')?f:C+f;
export const read=f=>new Uint8Array(readFileSync(path(f)));
