# Frontend guidelines

Follow the [Angular style guide](https://angular.dev/style-guide) and [Angular best practices](https://angular.dev/assets/context/best-practices.md). Match existing conventions when extending a feature and apply the patterns below to new code.

## Components and services

- Build new components, directives, and pipes as standalone. Omit `standalone: true` and explicit `OnPush` settings because Angular v22 already defaults to both.
- Declare component APIs with `input()` and `output()`. Use `model()` for values consumers are meant to bind two ways.
- Declare host bindings and listeners in the decorator's `host` metadata. Prefer `inject()` for dependency injection.
- Prefer `@Service()` for new root-scoped singletons. Register services that need a narrower lifetime with the owning route or component.

## State, forms, and templates

- Keep Angular's `strictTemplates` enabled. The frontend currently has TypeScript's `strict` mode disabled. Use explicit types where inference is unclear and narrow `unknown` values before use.
- Use signals for mutable local state and `computed()` for derived values. Use `linkedSignal()` when a derived value also needs to be writable and reset when its source changes. Use `AsyncPipe` when rendering observable streams directly.
- Prefer typed Signal Forms for new forms. Follow the existing forms approach when extending a feature.
- Use built-in control flow and track changing lists by a stable identifier. Use direct class and style bindings for simple cases, and import the specific directives and pipes a standalone template needs.

## Performance, accessibility, and localization

- Prefer lazy loading for feature routes outside the initial experience. Use `NgOptimizedImage` for static content images where supported.
- Keep rendering safe on the server. Guard browser-only APIs such as `window` and `localStorage`, and defer DOM measurements until after browser rendering.
- Meet WCAG AA. Use semantic HTML, keep keyboard focus visible, and verify focus order and keyboard interaction on affected screens. Use axe to catch automated accessibility violations.
- Mark user-facing text for translation with `i18n` in templates and `$localize` in TypeScript. Preserve existing message IDs when the meaning stays the same.
