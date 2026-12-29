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

// The API gives a short-lived form, then the file goes straight to S3.
export async function uploadInput(pageKey, file, name) {
  const { url, fields } = await callApi(pageKey, "inputs", { name });
  const form = new FormData();
  Object.entries(fields).forEach(([key, value]) => form.append(key, value));
  form.append("file", file); // S3 ignores anything after the file
  const response = await fetch(url, { method: "POST", body: form }).catch(() => null);
  if (!response?.ok) throw new Error("S3 did not accept the file. Try the upload again.");
}
