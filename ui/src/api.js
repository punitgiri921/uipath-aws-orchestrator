// CloudFront serves both this page and /api, so no web address is needed here.
export async function callApi(pageKey, path, body) {
  const response = await fetch(`/api/${path}`, {
    method: body ? "POST" : "GET",
    headers: { "x-api-key": pageKey, "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) {
    const text =
      response.status === 403
        ? "The page key was not accepted."
        : answer.error || answer.message || `The API answered ${response.status}.`;
    throw Object.assign(new Error(text), { status: response.status });
  }
  return answer;
}
