import { useState } from 'react'
import { Languages, ShieldCheck } from 'lucide-react'
import { apiFetch, apiErrorMessage } from '../lib/api.js'

export default function LoginPage({ lang, setLang, onLogin }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const ar = lang === 'ar'

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const result = await apiFetch('/api/auth/login', null, {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      })
      if (result.role !== 'physician' && result.role !== 'admin') {
        throw new Error('forbidden_role')
      }
      const identity = await apiFetch('/api/auth/me', result.access_token)
      onLogin({
        ...result,
        user_id: identity.user_id,
        profile_id: identity.profile_id,
        physician_approved: identity.physician_approved,
      })
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="login-page">
      <section className="login-panel">
        <div className="login-brand">
          <div className="brand-mark"><ShieldCheck size={25} aria-hidden="true" /></div>
          <div><strong>MediTrust AI</strong><span>{ar ? 'بوابة الرعاية الموثوقة' : 'Trusted care portal'}</span></div>
        </div>
        <button className="language-button" type="button" onClick={() => setLang(ar ? 'en' : 'ar')}>
          <Languages size={17} aria-hidden="true" /> {ar ? 'EN' : 'AR'}
        </button>
        <div className="login-heading">
          <span className="eyebrow">{ar ? 'دخول آمن' : 'SECURE ACCESS'}</span>
          <h1>{ar ? 'مرحباً بعودتك' : 'Welcome back'}</h1>
          <p>{ar ? 'سجّل الدخول إلى مساحة العمل السريرية والإدارية.' : 'Sign in to your clinical or administrative workspace.'}</p>
        </div>
        <form className="form-stack" onSubmit={submit}>
          <label>{ar ? 'البريد الإلكتروني' : 'Email address'}
            <input autoComplete="username" type="email" required value={email} onChange={(event) => setEmail(event.target.value)} />
          </label>
          <label>{ar ? 'كلمة المرور' : 'Password'}
            <input autoComplete="current-password" type="password" required value={password} onChange={(event) => setPassword(event.target.value)} />
          </label>
          {error && <div className="alert alert-error" role="alert">{error}</div>}
          <button className="button button-primary button-wide" disabled={busy}>
            {busy ? (ar ? 'جارٍ التحقق...' : 'Signing in...') : (ar ? 'تسجيل الدخول' : 'Sign in')}
          </button>
        </form>
        <p className="login-footnote">{ar ? 'تُحمى بيانات المرضى وتُتاح وفق الصلاحيات والموافقة.' : 'Patient records are protected by role-based access and consent.'}</p>
      </section>
    </main>
  )
}
