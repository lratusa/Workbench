import { ui } from "./locale.js";
/* Unlocking with Face ID (or Windows Hello and the like). Browsers allow it only on https. */
export const supported = location.protocol === "https:" && !!window.PublicKeyCredential;
export const label = () => /iPhone/.test(navigator.userAgent) ? "Face ID" : ui("a passkey", "通行密钥");
export const deviceReady = () => supported && PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable().catch(() => false);

const bytes = (text) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const text = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const withBytes = (list) => (list || []).map((k) => ({ ...k, id: bytes(k.id) }));
const plain = (made, ...parts) => ({
  id: made.id, rawId: text(made.rawId), type: made.type,
  response: Object.fromEntries(parts.map((p) => [p, text(made.response[p])])),
});

/* The question is fetched before the tap: iOS may refuse to open Face ID if the tap is followed by a wait.
   The server accepts a question once, for five minutes. */
export function question(load) {
  let asked = null, at = 0;
  return {
    get() {
      if (!asked || Date.now() - at > 4 * 60000) {
        at = Date.now();
        const mine = asked = load();
        mine.catch(() => { if (asked === mine) asked = null; });
      }
      return asked;
    },
    used() { asked = null; },
  };
}

export async function create(options) {
  return plain(await navigator.credentials.create({ publicKey: {
    ...options, challenge: bytes(options.challenge), user: { ...options.user, id: bytes(options.user.id) },
    excludeCredentials: withBytes(options.excludeCredentials),
  } }), "clientDataJSON", "attestationObject");
}

export async function answer(options) {
  return plain(await navigator.credentials.get({ publicKey: {
    ...options, challenge: bytes(options.challenge), allowCredentials: withBytes(options.allowCredentials),
  } }), "clientDataJSON", "authenticatorData", "signature");
}
