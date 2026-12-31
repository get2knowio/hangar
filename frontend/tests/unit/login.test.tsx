/* The OIDC sign-in screen carries the brand lockup (docs/brand/) and names the product for
   assistive technology once, as a heading, rather than through the decorative images. */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Login } from "../../src/app/Login";

describe("Login brand", () => {
  it("names the product as a heading and links to the IdP", () => {
    const { container } = render(<Login loginUrl="/auth/login" />);
    expect(screen.getByRole("heading", { level: 1, name: "Hangar" })).toBeInTheDocument();
    expect(container.querySelector('img[src="/brand/hangar-mark.svg"]')).toHaveAttribute("alt", "");
    expect(screen.getByRole("link", { name: "Sign in with SSO" })).toHaveAttribute("href", "/auth/login");
  });
});
