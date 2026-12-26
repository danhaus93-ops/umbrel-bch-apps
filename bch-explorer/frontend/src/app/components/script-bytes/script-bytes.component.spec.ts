import '@angular/compiler';
import { describe, expect, it } from 'vitest';
import { scriptByteRows } from './script-bytes.component';

describe('scriptByteRows', () => {
  it('aligns literal ASCII and placeholder bytes with the original hex pairs', () => {
    const row = scriptByteRows('6a0446555a0020ff', 0)[0];
    expect(row.offset).toBe('0000');
    expect(row.bytes.map((byte) => byte.hex).join(' ')).toBe(
      '6A 04 46 55 5A 00 20 FF'
    );
    expect(row.bytes.map((byte) => byte.ascii).join('')).toBe('j·FUZ· ·');
  });

  it('classifies byte categories at their boundaries', () => {
    const bytes = scriptByteRows('0008090a0b0c0d1f20217e7f80ff', 0).flatMap(
      (row) => row.bytes
    );
    expect(bytes.map((byte) => byte.category)).toEqual([
      'nul',
      'control',
      'whitespace',
      'whitespace',
      'control',
      'whitespace',
      'whitespace',
      'control',
      'whitespace',
      'printable',
      'printable',
      'control',
      'non-ascii',
      'non-ascii',
    ]);
  });

  it.each([4, 5, 6])(
    'uses %i bytes per mobile row without changing the page boundary',
    (width) => {
      const script = '41'.repeat(256) + '01020304050607';
      expect(scriptByteRows(script, 0, width)).toHaveLength(
        Math.ceil(256 / width)
      );
      expect(
        scriptByteRows(script, 1, width).map(({ offset, bytes }) => [
          offset,
          bytes.length,
        ])
      ).toEqual([
        ['0100', width],
        [(256 + width).toString(16).toUpperCase().padStart(4, '0'), 7 - width],
      ]);
    }
  );

  it('pages at exact byte boundaries and preserves offsets', () => {
    const script = '41'.repeat(256) + 'ff';
    expect(scriptByteRows(script, 0)).toHaveLength(32);
    expect(scriptByteRows(script, 1)).toEqual([
      {
        offset: '0100',
        bytes: [{ hex: 'FF', ascii: '·', category: 'non-ascii' }],
      },
    ]);
  });
});
