import { useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle, Building2, ClipboardCheck, FileKey2, Languages, RefreshCw,
  ShieldAlert, ShieldCheck, UserRoundCheck,
} from 'lucide-react'
import { apiErrorMessage, apiFetch } from '../lib/api.js'

function Skeleton({ className = '' }) {
  return <div className={`skeleton ${className}`} aria-label="Loading" />
}

function SectionHeading({ icon: Icon, title, detail, action }) {
  return (
    <div className="section-heading">
      <div className="section-title"><span className="section-icon"><Icon size={18} aria-hidden="true" /></span><div><h2>{title}</h2>{detail && <p>{detail}</p>}</div></div>
      {action}
    </div>
  )
}

export default function AdminDashboard({ session, lang, setLang, onLogout }) {
  const ar = lang === 'ar'
  const token = session.access_token
  const [idChecks, setIdChecks] = useState([])
  const [physicians, setPhysicians] = useState([])
  const [ledger, setLedger] = useState([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [ledgerValid, setLedgerValid] = useState(null)
  const [hospitalName, setHospitalName] = useState('')
  const [timezoneName, setTimezoneName] = useState('UTC')
  const [hospitalId, setHospitalId] = useState('')
  const [roomCode, setRoomCode] = useState('')
  const [roomName, setRoomName] = useState('')
  const [createdHospitals, setCreatedHospitals] = useState([])
  const [dismissedPhysicians, setDismissedPhysicians] = useState([])

  const refresh = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [checks, verifications, entries] = await Promise.all([
        apiFetch('/api/admin/id-checks', token),
        apiFetch('/api/admin/physician-verifications', token),
        apiFetch('/api/audit/ledger', token),
      ])
      setIdChecks(Array.isArray(checks) ? checks.filter((check) => Number(check.confidence) < 0.99) : [])
      setPhysicians(Array.isArray(verifications) ? verifications : [])
      setLedger(Array.isArray(entries) ? entries : [])
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setLoading(false)
    }
  }, [token, lang])

  useEffect(() => { refresh() }, [refresh])

  async function decideIdCheck(id, decision) {
    setBusy(id)
    setError('')
    setNotice('')
    try {
      await apiFetch(`/api/admin/id-checks/${encodeURIComponent(id)}/decide`, token, {
        method: 'POST',
        body: JSON.stringify({ decision }),
      })
      setNotice(ar ? 'تم تسجيل قرار التحقق.' : 'Identity verification decision recorded.')
      await refresh()
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setBusy('')
    }
  }

  async function decidePhysician(id, decision) {
    setBusy(id)
    setError('')
    setNotice('')
    try {
      await apiFetch(`/api/admin/physician-verifications/${encodeURIComponent(id)}/decide`, token, {
        method: 'POST',
        body: JSON.stringify({ decision }),
      })
      if (decision === 'reject') {
        setDismissedPhysicians((current) => [...current, id])
        setNotice(ar ? 'تم تسجيل الرفض. ستظل حالة الطبيب غير معتمدة.' : 'Rejection recorded. The physician remains unapproved.')
      } else {
        setNotice(ar ? 'تم اعتماد الطبيب.' : 'Physician approved.')
      }
      await refresh()
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setBusy('')
    }
  }

  async function createHospital(event) {
    event.preventDefault()
    setBusy('hospital')
    setError('')
    setNotice('')
    try {
      const result = await apiFetch('/api/admin/hospitals', token, {
        method: 'POST',
        body: JSON.stringify({ name: hospitalName, timezone_name: timezoneName }),
      })
      setCreatedHospitals((current) => [...current, result])
      setHospitalId(result.id)
      setHospitalName('')
      setNotice(ar ? `تم إنشاء المستشفى: ${result.name}` : `Hospital created: ${result.name}`)
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setBusy('')
    }
  }

  async function createRoom(event) {
    event.preventDefault()
    setBusy('room')
    setError('')
    setNotice('')
    try {
      await apiFetch(`/api/admin/hospitals/${encodeURIComponent(hospitalId.trim())}/rooms`, token, {
        method: 'POST',
        body: JSON.stringify({ room_code: roomCode, name: roomName }),
      })
      setRoomCode('')
      setRoomName('')
      setNotice(ar ? 'تم إنشاء الغرفة.' : 'Clinic room created.')
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setBusy('')
    }
  }

  async function verifyLedger() {
    setBusy('ledger')
    setError('')
    try {
      const result = await apiFetch('/api/audit/ledger/verify', token)
      setLedgerValid(result.valid === true)
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
      setLedgerValid(null)
    } finally {
      setBusy('')
    }
  }

  const pendingPhysicians = physicians.filter((physician) => !dismissedPhysicians.includes(physician.id))

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-lockup"><span className="brand-mark"><ShieldCheck size={21} aria-hidden="true" /></span><div><strong>MediTrust AI</strong><small>{ar ? 'بوابة الإدارة' : 'Administration portal'}</small></div></div>
        <div className="topbar-actions"><span className="user-chip"><span className="status-dot" />{ar ? 'مسؤول النظام' : 'System administrator'}</span><button className="language-button" type="button" onClick={() => setLang(ar ? 'en' : 'ar')}><Languages size={16} aria-hidden="true" />{ar ? 'EN' : 'AR'}</button><button className="button button-quiet" onClick={onLogout}>{ar ? 'تسجيل الخروج' : 'Sign out'}</button></div>
      </header>
      <main className="dashboard">
        <div className="page-intro"><div><span className="eyebrow">{ar ? 'إدارة النظام' : 'SYSTEM ADMINISTRATION'}</span><h1>{ar ? 'مركز الإدارة' : 'Administration center'}</h1><p>{ar ? 'إدارة التحقق والبنية التحتية ومراجعة سلامة سجل التدقيق.' : 'Manage verification, infrastructure, and audit-ledger integrity.'}</p></div><button className="button button-secondary" onClick={refresh} disabled={loading}><RefreshCw size={16} className={loading ? 'spin' : ''} aria-hidden="true" />{ar ? 'تحديث البيانات' : 'Refresh data'}</button></div>

        {error && <div className="alert alert-error" role="alert"><AlertTriangle size={17} aria-hidden="true" />{error}</div>}
        {notice && <div className="alert alert-success" role="status"><ShieldCheck size={17} aria-hidden="true" />{notice}</div>}

        <section className="panel">
          <SectionHeading icon={UserRoundCheck} title={ar ? 'التحقق من الهوية' : 'Identity verification'} detail={ar ? 'طلبات الهوية المعلقة ذات الثقة الأقل من 99%.' : 'Pending Egyptian National ID checks below the 99% confidence gate.'} />
          {loading ? <Skeleton className="skeleton-card" /> : idChecks.length === 0 ? <div className="empty-state compact-empty">{ar ? 'لا توجد فحوص هوية منخفضة الثقة معلقة.' : 'No low-confidence identity checks are pending.'}</div> : <div className="verification-list">{idChecks.map((check) => (
            <article className="verification-row" key={check.id}>
              <div><strong>{ar ? 'فحص رقم قومي' : 'National ID check'}</strong><p>{ar ? 'معرّف الحساب' : 'Account reference'} · {String(check.user_id).slice(-8)} <span className="badge badge-alert">{(Number(check.confidence) * 100).toFixed(2)}% · S_PEND (&lt;99%)</span></p></div>
              <div className="action-row"><button className="button button-primary button-small" disabled={busy === check.id} onClick={() => decideIdCheck(check.id, 'approve')}>{ar ? 'موافقة' : 'Approve'}</button><button className="button button-danger button-small" disabled={busy === check.id} onClick={() => decideIdCheck(check.id, 'reject')}>{ar ? 'رفض' : 'Reject'}</button></div>
            </article>
          ))}</div>}
        </section>

        <section className="panel">
          <SectionHeading icon={FileKey2} title={ar ? 'اعتماد الأطباء' : 'Physician credential verification'} detail={ar ? 'راجع التخصص ورقم الترخيص قبل اتخاذ قرار الاعتماد.' : 'Review specialty and license number before deciding on practice approval.'} />
          {loading ? <Skeleton className="skeleton-card" /> : pendingPhysicians.length === 0 ? <div className="empty-state compact-empty">{ar ? 'لا توجد طلبات اعتماد.' : 'No physician verification requests.'}</div> : <div className="verification-list">{pendingPhysicians.map((physician) => (
            <article className="verification-row" key={physician.id}>
              <div><strong>{physician.specialty || (ar ? 'تخصص غير محدد' : 'Specialty not provided')}</strong><p>{ar ? 'رقم الترخيص' : 'License'} · {physician.license_number || '—'} <span className="record-id">ID · {String(physician.id).slice(-8)}</span></p></div>
              <div className="action-row"><button className="button button-primary button-small" disabled={busy === physician.id} onClick={() => decidePhysician(physician.id, 'approve')}>{ar ? 'اعتماد' : 'Approve'}</button><button className="button button-danger button-small" disabled={busy === physician.id} onClick={() => decidePhysician(physician.id, 'reject')}>{ar ? 'رفض' : 'Reject'}</button></div>
            </article>
          ))}</div>}
          <p className="integration-note">{ar ? 'واجهة التحقق الحالية لا تُرجع ملف الشهادة نفسه؛ تُعرض بيانات الترخيص المتاحة فقط.' : 'The verification API does not provide the certificate file; only the available license metadata is shown.'}</p>
        </section>

        <section className="panel">
          <SectionHeading icon={Building2} title={ar ? 'المستشفيات والغرف' : 'Hospitals and clinic rooms'} detail={ar ? 'إنشاء مستشفى ثم إضافة غرف العيادات باستخدام معرّف المستشفى.' : 'Create a hospital, then add clinic rooms using its hospital ID.'} />
          <div className="admin-forms">
            <form className="form-stack form-card" onSubmit={createHospital}>
              <h3>{ar ? 'إنشاء مستشفى' : 'Create hospital'}</h3>
              <label>{ar ? 'اسم المستشفى' : 'Hospital name'}<input required maxLength={200} value={hospitalName} onChange={(event) => setHospitalName(event.target.value)} /></label>
              <label>{ar ? 'المنطقة الزمنية' : 'Timezone'}<input required maxLength={64} value={timezoneName} onChange={(event) => setTimezoneName(event.target.value)} /></label>
              <button className="button button-primary" disabled={busy === 'hospital'}>{ar ? 'إنشاء المستشفى' : 'Create hospital'}</button>
            </form>
            <form className="form-stack form-card" onSubmit={createRoom}>
              <h3>{ar ? 'إضافة غرفة عيادة' : 'Add clinic room'}</h3>
              <label>{ar ? 'معرّف المستشفى' : 'Hospital ID'}<input required value={hospitalId} onChange={(event) => setHospitalId(event.target.value)} list="created-hospital-ids" /></label>
              <datalist id="created-hospital-ids">{createdHospitals.map((hospital) => <option value={hospital.id} key={hospital.id}>{hospital.name}</option>)}</datalist>
              <label>{ar ? 'رمز الغرفة' : 'Room code'}<input required maxLength={40} value={roomCode} onChange={(event) => setRoomCode(event.target.value)} /></label>
              <label>{ar ? 'اسم الغرفة' : 'Room name'}<input required maxLength={120} value={roomName} onChange={(event) => setRoomName(event.target.value)} /></label>
              <button className="button button-primary" disabled={busy === 'room'}>{ar ? 'إنشاء الغرفة' : 'Create room'}</button>
            </form>
          </div>
          {createdHospitals.length > 0 && <div className="created-list"><strong>{ar ? 'المستشفيات المنشأة في هذه الجلسة' : 'Hospitals created in this session'}</strong>{createdHospitals.map((hospital) => <span key={hospital.id}>{hospital.name} <code>{hospital.id}</code></span>)}</div>}
        </section>

        <section className="panel">
          <SectionHeading icon={ShieldAlert} title={ar ? 'الأساور الذكية المفقودة' : 'Lost Smart Bands'} detail={ar ? 'قائمة الحظر الحالية محددة بصلاحيات المريض.' : 'The existing lost-band endpoint is patient-scoped.'} />
          <div className="alert alert-warning"><AlertTriangle size={17} aria-hidden="true" />{ar ? 'لا يمكن للمسؤول حظر السوار عبر الواجهة الخلفية الحالية؛ نقطة النهاية /api/band/{band_id}/lost تتطلب دور المريض وتستخدم معرّف السوار، لا band_uid. لم يُرسل طلب غير مصرح به.' : 'The current backend cannot blocklist a band from the admin portal: /api/band/{band_id}/lost requires the patient role and a band ID, not band_uid. No unauthorized request was sent.'}</div>
        </section>

        <section className="panel">
          <SectionHeading icon={ClipboardCheck} title={ar ? 'سجل التدقيق المقاوم للعبث' : 'Tamper-evident audit ledger'} detail={ar ? 'بيانات وصفية وبصمات SHA-256 فقط؛ لا تُعرض تفاصيل الحمولة السريرية.' : 'Metadata and SHA-256 hashes only; clinical payload details are never rendered.'} action={<button className="button button-secondary button-small" onClick={verifyLedger} disabled={busy === 'ledger'}>{ar ? 'التحقق من السلسلة' : 'Verify chain'}</button>} />
          {ledgerValid !== null && <div className={`alert ${ledgerValid ? 'alert-success' : 'alert-error'}`} role="status">{ledgerValid ? (ar ? 'السلسلة سليمة.' : 'Ledger chain is valid.') : (ar ? 'فشل التحقق من سلامة السلسلة.' : 'Ledger chain integrity check failed.')}</div>}
          {loading ? <Skeleton className="skeleton-card" /> : ledger.length === 0 ? <div className="empty-state compact-empty">{ar ? 'لا توجد سجلات تدقيق.' : 'No audit entries found.'}</div> : <div className="ledger-list">{ledger.map((entry) => (
            <article className="ledger-row" key={entry.id}>
              <div className="ledger-sequence">#{entry.sequence}</div>
              <div className="ledger-event"><strong>{entry.event_type}</strong><span>{entry.created_at ? new Date(entry.created_at).toLocaleString(ar ? 'ar-EG' : 'en-US') : '—'}</span></div>
              <div className="hash-values"><span><small>{ar ? 'البصمة' : 'SHA-256'}</small><code title={entry.entry_hash}>{entry.entry_hash}</code></span><span><small>{ar ? 'السابق' : 'Previous hash'}</small><code title={entry.previous_hash}>{entry.previous_hash}</code></span></div>
            </article>
          ))}</div>}
          <p className="privacy-note"><ShieldCheck size={14} aria-hidden="true" />{ar ? 'تفاصيل الأحداث مخفية عمداً لحماية بيانات المرضى.' : 'Event details are intentionally withheld to protect patient information.'}</p>
        </section>
      </main>
    </div>
  )
}
