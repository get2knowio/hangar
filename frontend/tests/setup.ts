// jest-dom's vitest entry registers its matchers on vitest's own `expect` and augments
// vitest's `Assertion` types. The bare "@testing-library/jest-dom" entry types them on the
// global `jest.Matchers`, which vitest 5 no longer reads, so tsc would reject every matcher.
import "@testing-library/jest-dom/vitest";
