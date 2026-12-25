import { expect } from '@open-wc/testing';
import marketingFonts from './marketing-fonts.css?inline';
import landingStyles from './landing.css?inline';
import mainCss from '../main.css?inline';

/**
 * DESIGN Typography: Inter for body and UI on marketing surfaces, from
 * self-hosted woff2 only. The landing page named Inter for months without
 * a file behind it, so these tests pin the file, the import and the use.
 */
describe('marketing sans face', () => {
  it('declares Inter from our own origin only', () => {
    const urls = [...marketingFonts.matchAll(/url\(['"]?([^'")]+)/g)].map(
      (match) => match[1]
    );
    expect(urls).to.have.length(2);
    for (const url of urls) {
      expect(url).to.match(/^\/fonts\/inter\/[\w-]+\.woff2$/);
    }
    expect(marketingFonts).to.contain("font-family: 'Inter'");
    expect(marketingFonts).to.contain('font-display: swap');
  });

  it('covers every weight the landing page uses with one variable file', () => {
    const weights = [...marketingFonts.matchAll(/font-weight:\s*([^;]+);/g)];
    expect(weights.map((match) => match[1].trim())).to.deep.equal([
      '100 900',
      '100 900',
    ]);
  });

  it('is loaded at document level and used by the landing page', () => {
    expect(mainCss).to.contain('marketing-fonts.css');
    expect(marketingFonts).to.match(/--marketing-font-sans:\s*'Inter',/);
    expect(landingStyles).to.match(
      /:host\s*{[^}]*font-family:\s*var\(--marketing-font-sans/
    );
  });

  it('lets controls inherit the face instead of the browser default', () => {
    expect(landingStyles).to.match(
      /button,\s*input,\s*select,\s*textarea\s*{[^}]*font-family:\s*inherit/
    );
  });
});
