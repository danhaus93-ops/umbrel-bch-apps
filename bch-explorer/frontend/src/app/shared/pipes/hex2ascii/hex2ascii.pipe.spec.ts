import { describe, expect, it } from 'vitest';
import { Hex2asciiPipe } from './hex2ascii.pipe';

describe('Hex2asciiPipe', () => {
  const pipe = new Hex2asciiPipe();

  it('keeps miner text alongside escaped binary bytes', () => {
    const coinbase =
      '0360f70e0418f0176b0e736f6c6f706f6f6c2e6f7267417250f99e58d0c98e6c8c3b2d00';
    expect(pipe.transform(coinbase, 'compact')).toBe(
      '\\x03`\\xF7\\x0E\\x04\\x18\\xF0\\x17k\\x0Esolopool.orgArP\\xF9\\x9EX\\xD0Ɏl\\x8C;-\\x00'
    );
  });

  it('preserves both CashFusion pushes in order', () => {
    const asm =
      'OP_RETURN OP_PUSHBYTES_4 46555a00 OP_PUSHBYTES_32 fb1e536c8aaac6a29cbaddd5163fa039adfa89f2d1b2cca86a9371c4efaa3622';
    expect(pipe.transform(asm, 'compact')).toBe(
      'FUZ\\x00 \\xFB\\x1ESl\\x8A\\xAAƢ\\x9C\\xBA\\xDD\\xD5\\x16?\\xA09\\xAD\\xFA\\x89\\xF2Ѳ̨j\\x93q\\xC4\\xEF\\xAA6"'
    );
  });

  it('preserves Unicode and distinguishes controls, invalid bytes and literal escapes', () => {
    expect(
      pipe.transform('436166c3a9e8a18cf09f9880efbfbdefbbbf', 'compact')
    ).toBe('Café行😀�\\uFEFF');
    expect(pipe.transform('4100090a0d7f85c2855c305c783030', 'compact')).toBe(
      'A\\x00\\x09\\x0A\\x0D\\x7F\\x85\\u0085\\\\0\\\\x00'
    );
    expect(pipe.transform('41090a0d42', 'multiline')).toBe('A\t\n\\x0DB');
  });

  it('recovers byte by byte and respects push boundaries', () => {
    expect(
      pipe.transform('41ffc241e28242f080808043eda080f490808044', 'compact')
    ).toBe(
      'A\\xFF\\xC2A\\xE2\\x82B\\xF0\\x80\\x80\\x80C\\xED\\xA0\\x80\\xF4\\x90\\x80\\x80D'
    );
    expect(
      pipe.transform('OP_RETURN OP_PUSHBYTES_1 c3 OP_PUSHDATA1 a9', 'compact')
    ).toBe('\\xC3 \\xA9');
  });

  it('keeps escape and Unicode segments whole at display limits', () => {
    const data = '4100f09f98805c783030';
    const segments = pipe.segments(data);
    expect(segments.map(({ text }) => text).join('')).toBe(
      pipe.transform(data, 'compact')
    );
    expect(segments.map(({ escape }) => escape)).toEqual([
      false,
      true,
      false,
      true,
      false,
    ]);
    expect(pipe.segments(data, 'compact', 4)).toEqual([
      { text: 'A', escape: false },
    ]);
    expect(pipe.segments(data, 'compact', 6)).toEqual([
      { text: 'A', escape: false },
      { text: '\\x00', escape: true, category: 'nul' },
    ]);
  });

  it('shows readable miner labels and OP_RETURN text by default', () => {
    const script = '03f70e1a4d696e656420627920416e74506f6f6c00';
    expect(pipe.transform(script)).toBe('Mined by AntPool');
    expect(pipe.transform(script, 'compact')).toContain(
      'Mined by AntPool\\x00'
    );
    expect(pipe.transform('OP_RETURN OP_PUSHBYTES_4 46555a00')).toBe('FUZ');
  });

  it('decodes the bare OP_RETURN operand used by locally built previews', () => {
    expect(pipe.transform('OP_RETURN 48656c6c6f00')).toBe('Hello');
    expect(pipe.transform('OP_RETURN 48656c6c6f00', 'multiline')).toBe(
      'Hello\\x00'
    );
  });

  it('classifies escaped bytes without coloring readable text or literal slashes', () => {
    const segments = pipe.segments('46555a00090a0d01c285ff5c', 'multiline');
    expect(segments.map(({ category }) => category)).toEqual([
      undefined,
      'nul',
      undefined,
      'whitespace',
      'control',
      'control',
      'non-ascii',
      undefined,
    ]);
    expect(segments.map(({ text }) => text).join('')).toBe(
      'FUZ\\x00\t\n\\x0D\\x01\\u0085\\xFF\\\\'
    );
  });

  it('ignores malformed hex without fabricating bytes', () => {
    for (const input of [
      '',
      ' ',
      'a',
      '4g',
      'OP_RETURN',
      'OP_RETURN 4g',
      'OP_RETURN abc',
      'OP_RETURN OP_PUSHNUM_1 41',
    ]) {
      expect(pipe.transform(input)).toBe('');
    }
    expect(
      pipe.transform('OP_RETURN  OP_PUSHBYTES_1 gg OP_PUSHDATA2  4A')
    ).toBe('J');
  });
});
