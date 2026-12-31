// Report only operational metadata. Axios errors may contain headers and request bodies.
export function reportError(context, error, extra = {}) {
  console.error(`[${context}]`, {
    status: error?.status,
    code: error?.code,
    consecutiveFailures: extra.consecutiveFailures,
  })
}
