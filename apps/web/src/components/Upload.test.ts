import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import { uploadErrorMessage } from "./Upload";

describe("uploadErrorMessage", () => {
  it("uses the API's detail string for an ApiError, not Error's default 'Name: message' rendering", () => {
    const err = new ApiError(400, "not a valid EPUB");
    expect(uploadErrorMessage(err)).toBe("not a valid EPUB");
    // Sanity check the bug this guards against: String(err) would have
    // included the constructor name prefix.
    expect(String(err)).toBe("ApiError: not a valid EPUB");
  });

  it("uses .message for a plain Error", () => {
    expect(uploadErrorMessage(new Error("network down"))).toBe("network down");
  });

  it("falls back to String(err) for a non-Error throw", () => {
    expect(uploadErrorMessage("boom")).toBe("boom");
    expect(uploadErrorMessage(42)).toBe("42");
  });
});
