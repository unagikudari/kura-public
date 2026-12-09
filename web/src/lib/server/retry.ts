/** Waiting out an API reload (kuralead 2026-11-29, owner: 「500 が頻繁でまともに閲覧できない」; 2026-12-05: reload で画像も
 *  一覧も落とさない). kura-api refuses or drops connections while it restarts or swaps workers; a migration reload stops
 *  and starts it, 6-9 s on 12-05 (18:52, 19:04, 19:13, 19:32 in kura-edge's log). Both the sign-in check
 *  (server/access.ts) and the proxied read (server/proxy.ts) wait with the same backoff, so neither turns a reload
 *  into an error page. */

// 0.25 + 0.5 + 1 + 2 + 4 + 4 = 11.75 s: longer than the longest migration restart seen (9 s at 19:13 on 12-05)
export const RETRY_DELAYS_MS = [250, 500, 1000, 2000, 4000, 4000];

const CONNECTION_CODES = new Set(['ECONNREFUSED', 'ECONNRESET', 'ECONNABORTED', 'EPIPE',
  'UND_ERR_SOCKET', 'UND_ERR_CONNECT_TIMEOUT', 'UND_ERR_CLOSED']);

function causeCode(err: unknown): string | undefined {
  const cause = (err as { cause?: { code?: string; cause?: { code?: string } } } | undefined)?.cause;
  return cause?.code ?? cause?.cause?.code;
}

// The upstream was not reached or dropped the connection: nothing was answered.
export function isConnectionFailure(err: unknown): boolean {
  const code = causeCode(err);
  return code !== undefined && CONNECTION_CODES.has(code);
}

// Refused at connect: the request never reached the API at all.
export function isRefusedConnect(err: unknown): boolean {
  return causeCode(err) === 'ECONNREFUSED';
}

export function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve();
    const t = setTimeout(resolve, ms);
    signal?.addEventListener('abort', () => { clearTimeout(t); resolve(); }, { once: true });
  });
}
