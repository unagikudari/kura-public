import { error, redirect } from '@sveltejs/kit';
import { poolLinkTarget } from '#lib/poolLink.ts';
import type { RequestHandler } from './$types';

// Temporary (302), not permanent: a browser must not remember it if /pool/<id> ever becomes its own page.
export const GET: RequestHandler = ({ params }) => {
  const to = poolLinkTarget(params.id);
  if (!to) throw error(404, 'Not found');
  throw redirect(302, to);
};
