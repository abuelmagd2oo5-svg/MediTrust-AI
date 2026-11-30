import { useCallback, useEffect, useState } from 'react'
import LoginPage from './pages/LoginPage.jsx'
import PhysicianDashboard from './pages/PhysicianDashboard.jsx'
import AdminDashboard from './pages/AdminDashboard.jsx'
import { apiFetch, SESSION_KEY } from './lib/api.js'

function routeForRole(role) {
  return role === 'admin' ? '/admin' : '/physician'
}

export default function App() {
  const [lang, setLang] = useState('ar')
  const [session, setSession] = useState(null)
  const [booting, setBooting] = useState(true)
  const [path, setPath] = useState(window.location.pathname)

  const navigate = useCallback((nextPath, replace = false) => {
    if (replace) window.history.replaceState({}, '', nextPath)
    else window.history.pushState({}, '', nextPath)
    setPath(nextPath)
  }, [])

  useEffect(() => {
    const handlePopState = () => setPath(window.location.pathname)
    window.addEventListener('popstate', handlePopState)
    return () => window.removeEventListener('popstate', handlePopState)
  }, [])

  useEffect(() => {
    document.documentElement.lang = lang
    document.documentElement.dir = lang === 'ar' ? 'rtl' : 'ltr'
  }, [lang])

  useEffect(() => {
    let active = true
    async function restoreSession() {
      try {
        const saved = JSON.parse(sessionStorage.getItem(SESSION_KEY) || 'null')
        if (!saved?.access_token || !['physician', 'admin'].includes(saved.role)) return
        const identity = await apiFetch('/api/auth/me', saved.access_token)
        if (!active || identity.role !== saved.role) return
        const restored = {
          ...saved,
          user_id: identity.user_id,
          profile_id: identity.profile_id,
          physician_approved: identity.physician_approved,
        }
        setSession(restored)
        sessionStorage.setItem(SESSION_KEY, JSON.stringify(restored))
        const correctPath = routeForRole(identity.role)
        if (window.location.pathname !== correctPath) navigate(correctPath, true)
      } catch {
        sessionStorage.removeItem(SESSION_KEY)
      } finally {
        if (active) setBooting(false)
      }
    }
    restoreSession()
    return () => { active = false }
  }, [navigate])

  function login(result) {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(result))
    setSession(result)
    navigate(routeForRole(result.role), true)
  }

  async function logout() {
    const currentSession = session
    sessionStorage.removeItem(SESSION_KEY)
    setSession(null)
    navigate('/', true)
    if (currentSession?.access_token) {
      try {
        await apiFetch('/api/auth/logout', currentSession.access_token, { method: 'POST' })
      } catch {
        // Local credentials are cleared even if token revocation is unavailable.
      }
    }
  }

  if (booting) return <main className="boot-screen"><div className="brand-mark">M</div><div className="skeleton boot-skeleton" /></main>
  if (!session) return <LoginPage lang={lang} setLang={setLang} onLogin={login} />

  const expectedPath = routeForRole(session.role)
  if (path !== expectedPath) {
    navigate(expectedPath, true)
    return <main className="boot-screen"><div className="skeleton boot-skeleton" /></main>
  }

  return (
    <>
      {session.role === 'physician'
        ? <PhysicianDashboard session={session} lang={lang} setLang={setLang} onLogout={logout} />
        : <AdminDashboard session={session} lang={lang} setLang={setLang} onLogout={logout} />}
    </>
  )
}
