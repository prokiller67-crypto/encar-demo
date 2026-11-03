let loading

export function loadGoogle() {
  if (window.google?.accounts?.id) return Promise.resolve(window.google.accounts.id)
  if (loading) return loading
  loading = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    const fail = () => { clearTimeout(timer); script.remove(); loading = null; reject(new Error('Не удалось загрузить Google. Повторите попытку или войдите по паролю.')) }
    const timer = setTimeout(fail, 12000)
    script.src = 'https://accounts.google.com/gsi/client?hl=ru'
    script.async = true
    script.onload = () => {
      clearTimeout(timer)
      if (window.google?.accounts?.id) resolve(window.google.accounts.id)
      else fail()
    }
    script.onerror = fail
    document.head.appendChild(script)
  })
  return loading
}
