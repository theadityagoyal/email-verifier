// <input type="email" data-verify-url="/signup/check-email">
// <script defer src="/signup-widget.js"></script>
// Your own rate-limited server route accepts {email}, calls the verifier with
// its secret X-API-Key and returns only {result}. Never expose a key here.
document.querySelectorAll('input[type=email][data-verify-url]').forEach(input => {
  const url = new URL(input.dataset.verifyUrl, location.origin)
  if (url.origin !== location.origin) return
  const status = document.createElement('small')
  status.setAttribute('role','status')
  input.after(status)
  let pending
  input.addEventListener('input', () => {
    pending?.abort()
    status.textContent = ''
  })
  input.addEventListener('blur', async () => {
    if (!input.value || !input.validity.valid) return
    pending?.abort()
    const request = pending = new AbortController()
    status.textContent = 'Checking address…'
    try {
      const response = await fetch(url, {
        signal:request.signal, method:'POST', redirect:'error',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({email:input.value})
      })
      if (!response.ok) throw new Error()
      const {result} = await response.json()
      if (!request.signal.aborted) status.textContent = result==='unsafe'
        ? 'Please check the spelling or use another email.'
        : result==='safe' ? 'Address checked.' : 'Please confirm the address is correct.'
    } catch {
      if (!request.signal.aborted) status.textContent = 'Check unavailable. Please review your address.'
    }
  })
})
