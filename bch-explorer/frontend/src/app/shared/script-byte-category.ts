export function byteCategory(byte: number) {
  if (byte === 0) {
    return 'nul';
  }
  if (byte >= 0x21 && byte <= 0x7e) {
    return 'printable';
  }
  if ([0x09, 0x0a, 0x0c, 0x0d, 0x20].includes(byte)) {
    return 'whitespace';
  }
  return byte < 0x80 ? 'control' : 'non-ascii';
}
