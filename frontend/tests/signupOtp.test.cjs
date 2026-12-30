const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const context = fs.readFileSync(path.resolve(__dirname, "../src/context/AuthContext.tsx"), "utf8");
const signup = fs.readFileSync(path.resolve(__dirname, "../src/pages/Signup.tsx"), "utf8");

test("email/password signup waits for the signup-only OTP screen before setting the user", () => {
  assert.match(context, /api\.post\("\/auth\/signup",/);
  assert.match(context, /api\.post\("\/auth\/signup\/verify",/);
  assert.match(context, /api\.post\("\/auth\/signup\/resend-otp",/);
  const signupMethod = context.slice(context.indexOf("const signup ="), context.indexOf("const verifySignupOtp ="));
  assert.doesNotMatch(signupMethod, /setUser\(/);
  assert.match(signup, /data-testid="signup-otp-form"/);
  assert.match(signup, /data-testid="signup-otp-verify-button"/);
  assert.match(signup, /data-testid="signup-otp-resend-button"/);
});

test("normal login continues to call only the login endpoint", () => {
  const loginMethod = context.slice(context.indexOf("const login ="), context.indexOf("const signup ="));
  assert.match(loginMethod, /api\.post\("\/auth\/login",/);
  assert.doesNotMatch(loginMethod, /signup\/verify|signup\/resend/);
});
