# JungleTicker Privacy Policy

**Last Updated:** December 8, 2026

JungleTicker does **not** collect, store, sell, or share any personal information.

## Information Used During Sign-In

When Google OAuth2 access control is enabled on `sound-player`:

- JungleTicker requests the minimal `openid`, `email`, and `profile` scopes solely to verify your identity when you sign in.
- Your email address and display name are held only in a signed, `HttpOnly` session cookie in your own browser for the duration of your session (and checked against an optional `ALLOWED_EMAILS` allowlist if configured by the operator).
- JungleTicker does **not** store user profiles, credentials, or personal activity in any database.

## Cookies, Tracking, and Third Parties

- **No tracking or analytics:** JungleTicker does not use advertising, analytics, or third-party tracking cookies.
- **No third-party sharing:** No user data is transmitted or shared with any third party outside of the standard Google OAuth2 sign-in flow initiated by the user.
- **Public data only:** All financial headlines, market index quotes, and audio soundscapes displayed by the application come from public market feeds.

## Signing Out

Signing out via `/auth/logout` or clearing your browser cookies immediately removes the session cookie.

## Contact

For questions about this deployment, contact the repository or site administrator listed on the Google OAuth consent screen.
