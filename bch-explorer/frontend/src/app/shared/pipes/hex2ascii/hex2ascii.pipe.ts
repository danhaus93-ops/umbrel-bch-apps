import { Pipe, PipeTransform } from '@angular/core';
import { byteCategory } from '@app/shared/script-byte-category';

export interface ScriptPreviewSegment {
  text: string;
  escape: boolean;
  category?: ReturnType<typeof byteCategory>;
}

export type ScriptPreviewMode = 'multiline' | 'compact' | 'readable';

@Pipe({
  name: 'hex2ascii',
  standalone: false,
})
export class Hex2asciiPipe implements PipeTransform {
  private readonly decoder = new TextDecoder('utf-8', {
    fatal: true,
    ignoreBOM: true,
  });

  transform(
    input: string,
    mode: ScriptPreviewMode = 'readable',
    limit = Infinity
  ): string {
    if (mode === 'readable') {
      return this.readable(input).slice(0, limit);
    }
    return this.segments(input, mode, limit)
      .map(({ text }) => text)
      .join('');
  }

  readable(input: string): string {
    return this.segments(input)
      .map(({ text, escape }) => {
        if (!escape) {
          return text;
        }
        return text === '\\\\' ? '\\' : '';
      })
      .join('');
  }

  segments(
    input: string,
    mode: ScriptPreviewMode = 'compact',
    limit = Infinity
  ): ScriptPreviewSegment[] {
    if (!input?.trim()) {
      return [];
    }

    const hex = /^(?:[0-9a-f]{2})+$/i;
    const tokens = input.trim().split(/\s+/);
    // Locally built OP_RETURN previews use an unprefixed hex operand.
    if (tokens.length === 2 && tokens[0] === 'OP_RETURN') {
      tokens.shift();
    }
    const operands =
      tokens.length === 1
        ? tokens.filter((token) => hex.test(token))
        : tokens.filter(
            (token, index) =>
              index > 0 &&
              /^OP_(?:PUSHBYTES_\d+|PUSHDATA[124])$/.test(tokens[index - 1]) &&
              hex.test(token)
          );

    const segments: ScriptPreviewSegment[] = [];
    let remaining = limit;
    const append = (
      text: string,
      escape = false,
      category?: ScriptPreviewSegment['category']
    ): boolean => {
      if (text.length > remaining) {
        return false;
      }
      remaining -= text.length;
      const previous = segments.at(-1);
      if (!escape && previous && !previous.escape) {
        previous.text += text;
      } else {
        segments.push(category ? { text, escape, category } : { text, escape });
      }
      return true;
    };

    for (const [index, operand] of operands.entries()) {
      if (
        (index > 0 && !append(' ')) ||
        !this.format(operand, mode === 'multiline', append)
      ) {
        break;
      }
    }
    return segments;
  }

  private format(
    hex: string,
    multiline: boolean,
    append: (
      text: string,
      escape?: boolean,
      category?: ScriptPreviewSegment['category']
    ) => boolean
  ): boolean {
    const bytes = Uint8Array.from(hex.match(/../g)!, (pair) =>
      parseInt(pair, 16)
    );

    for (let index = 0; index < bytes.length;) {
      const byte = bytes[index];
      const escape = '\\x' + hex.slice(index * 2, index * 2 + 2).toUpperCase();

      if (byte < 0x80) {
        if (byte === 0x5c) {
          if (!append('\\\\', true)) return false;
        } else if (
          (byte < 0x20 || byte === 0x7f) &&
          !(multiline && (byte === 9 || byte === 10))
        ) {
          if (!append(escape, true, byteCategory(byte))) return false;
        } else {
          if (!append(String.fromCharCode(byte))) return false;
        }
        index++;
        continue;
      }

      // Decode only the candidate sequence, so an invalid lead never eats later text.
      let length = 0;
      if (byte >= 0xc2 && byte <= 0xf4) {
        length = byte < 0xe0 ? 2 : byte < 0xf0 ? 3 : 4;
      }

      let decoded = '';
      if (
        length &&
        index + length <= bytes.length &&
        (bytes[index + 1] & 0xc0) === 0x80
      ) {
        try {
          decoded = this.decoder.decode(bytes.subarray(index, index + length));
        } catch {
          // A malformed sequence is represented one byte at a time.
        }
      }

      if (!decoded) {
        if (!append(escape, true, byteCategory(byte))) return false;
        index++;
        continue;
      }

      const codePoint = decoded.charCodeAt(0);
      if ((codePoint >= 0x80 && codePoint <= 0x9f) || codePoint === 0xfeff) {
        if (
          !append(
            '\\u' + codePoint.toString(16).toUpperCase().padStart(4, '0'),
            true,
            'control'
          )
        )
          return false;
      } else {
        if (!append(decoded)) return false;
      }
      index += length;
    }

    return true;
  }
}
