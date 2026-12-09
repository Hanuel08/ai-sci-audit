# Accessibility Baseline

Target: WCAG 2.2 AA.

## Must-have
- All functionality operable via keyboard.
- Visible focus indicators; no keyboard traps.
- Semantic HTML first; ARIA only when native semantics are insufficient.
- Every image has a text alternative; decorative images are explicitly marked.
- Form fields have labels; errors are identified in text, not by color alone.
- Color contrast >= 4.5:1 for text, >= 3:1 for large text and UI components.
- Text scales to 200% without loss of content or function.
- Respects prefers-reduced-motion.

## Process
- Automated checks (axe, Lighthouse) catch ~30%. Manual keyboard + screen-reader checks are required for confidence.
- Accessibility review is part of the PR checklist for any UI change.
- Never claim WCAG compliance without documented evidence.

