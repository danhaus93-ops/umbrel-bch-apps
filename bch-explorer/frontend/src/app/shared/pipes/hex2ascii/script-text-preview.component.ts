import { Component, computed, input } from '@angular/core';
import { Hex2asciiPipe } from './hex2ascii.pipe';

@Component({
  selector: 'app-script-text-preview',
  standalone: true,
  template:
    '@for (segment of segments(); track $index) {<span [class.escape]="segment.escape" [style.--escape-color]="segment.category ? \'var(--script-byte-\' + segment.category + \', var(--fg))\' : null">{{ segment.text }}</span>}',
  styles: `
    .escape {
      white-space: nowrap;
      color: var(--escape-color, currentColor);
      color: color-mix(
        in srgb,
        var(--escape-color, currentColor) 90%,
        currentColor
      );
    }
  `,
})
export class ScriptTextPreviewComponent {
  readonly asm = input.required<string>();
  readonly expanded = input(false);
  private readonly formatter = new Hex2asciiPipe();
  protected readonly segments = computed(() =>
    this.formatter.segments(
      this.asm(),
      'multiline',
      this.expanded() ? Infinity : 1000
    )
  );
}
