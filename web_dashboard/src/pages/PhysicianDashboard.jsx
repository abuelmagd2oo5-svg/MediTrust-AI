import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle, Check, ChevronLeft, ChevronRight, ClipboardCheck,
  FileText, HeartPulse, Languages, RefreshCw, ShieldCheck, Stethoscope,
} from 'lucide-react'
import { apiErrorMessage, apiFetch } from '../lib/api.js'

const CRITICAL_ATTRIBUTES = new Set(['blood_group', 'allergy', 'medication_dose'])

function Skeleton({ className = '' }) {
  return <div className={`skeleton ${className}`} aria-label="Loading" />
}

function ConfidenceBadge({ value, lang }) {
  const score = typeof value === 'number' ? value : null
  const passed = score !== null && score >= 0.99
  const gate = score === null ? (lang === 'ar' ? 'البوابة غير محددة' : 'Gate unknown') : passed ? '≥ 99%' : '< 99%'
  return (
    <span className={`badge ${passed ? 'badge-success' : 'badge-alert'}`}>
      {score === null ? (lang === 'ar' ? 'مراجعة بشرية مطلوبة' : 'Human review required') : `${lang === 'ar' ? 'الثقة' : 'Confidence'} ${passed ? Math.round(score * 100) : (score * 100).toFixed(1)}%`}
      <span className="badge-gate">{gate}</span>
    </span>
  )
}

function SectionHeading({ icon: Icon, title, detail, action }) {
  return (
    <div className="section-heading">
      <div className="section-title"><span className="section-icon"><Icon size={18} aria-hidden="true" /></span><div><h2>{title}</h2>{detail && <p>{detail}</p>}</div></div>
      {action}
    </div>
  )
}

export default function PhysicianDashboard({ session, lang, setLang, onLogout }) {
  const ar = lang === 'ar'
  const [queue, setQueue] = useState({ medical_fields: [], id_checks: [] })
  const [appointments, setAppointments] = useState([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [correctedValue, setCorrectedValue] = useState('')
  const [profileAppointment, setProfileAppointment] = useState(null)
  const [profileResources, setProfileResources] = useState([])
  const [conflictResources, setConflictResources] = useState([])
  const [conflictError, setConflictError] = useState('')
  const [fhirExport, setFhirExport] = useState(null)
  const [profileLoading, setProfileLoading] = useState(false)
  const token = session.access_token
  const approved = session.physician_approved === true

  const refresh = useCallback(async () => {
    if (!approved) return
    setLoading(true)
    setError('')
    try {
      const [nextQueue, nextAppointments] = await Promise.all([
        apiFetch('/api/clinical/review-queue', token),
        apiFetch('/api/scheduling/appointments', token),
      ])
      setQueue({
        medical_fields: Array.isArray(nextQueue.medical_fields) ? nextQueue.medical_fields : [],
        id_checks: Array.isArray(nextQueue.id_checks) ? nextQueue.id_checks : [],
      })
      setAppointments(Array.isArray(nextAppointments) ? nextAppointments : [])
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setLoading(false)
    }
  }, [approved, token, lang])

  useEffect(() => { refresh() }, [refresh])

  const reviewItems = queue.medical_fields
  const currentTask = reviewItems[0] || null
  const currentResource = currentTask?.resource || null
  const currentData = currentResource?.resource || {}
  const conflicts = useMemo(
    () => reviewItems.filter((item) => item.resource?.verification_state === 'S_CONF'),
    [reviewItems],
  )
  const activeConflict = conflicts[0] || null

  useEffect(() => {
    setCorrectedValue(String(currentData.value || ''))
  }, [currentTask?.task_id])

  useEffect(() => {
    let active = true
    async function loadVerifiedConflictValue() {
      const incoming = activeConflict?.resource
      setConflictResources([])
      setConflictError('')
      if (!incoming?.patient_id) return
      try {
        const result = await apiFetch(`/api/clinical/patients/${encodeURIComponent(incoming.patient_id)}/resources`, token)
        if (active) setConflictResources(Array.isArray(result.resources) ? result.resources : [])
      } catch (requestError) {
        if (active) setConflictError(apiErrorMessage(requestError, lang))
      }
    }
    loadVerifiedConflictValue()
    return () => { active = false }
  }, [activeConflict?.task_id, token, lang])

  const verifiedConflict = useMemo(() => {
    if (!activeConflict) return null
    const incoming = activeConflict.resource?.resource || {}
    return conflictResources.find((item) => {
      const resource = item.resource || {}
      return item.verification_state === 'S_VER'
        && item.is_current
        && resource.attribute_key === incoming.attribute_key
        && resource.identity_key === incoming.identity_key
    }) || null
  }, [activeConflict, conflictResources])

  async function reviewResource(resourceId, resolution) {
    if (!resourceId) return
    setBusy('review')
    setError('')
    setNotice('')
    try {
      await apiFetch(`/api/clinical/resources/${encodeURIComponent(resourceId)}/review`, token, {
        method: 'POST',
        body: JSON.stringify({ resolution }),
      })
      setNotice(ar ? 'تم تسجيل قرار المراجعة.' : 'Review decision recorded.')
      await refresh()
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setBusy('')
    }
  }

  async function decideAppointment(appointmentId, decision) {
    setBusy(appointmentId)
    setError('')
    try {
      await apiFetch(`/api/appointments/${encodeURIComponent(appointmentId)}/decide`, token, {
        method: 'POST',
        body: JSON.stringify({ decision }),
      })
      await refresh()
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setBusy('')
    }
  }

  async function completeAppointment(appointmentId) {
    setBusy(appointmentId)
    setError('')
    try {
      await apiFetch(`/api/appointments/${encodeURIComponent(appointmentId)}/complete`, token, { method: 'POST' })
      if (profileAppointment?.id === appointmentId) closeProfile()
      await refresh()
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setBusy('')
    }
  }

  function closeProfile() {
    setProfileAppointment(null)
    setProfileResources([])
    setFhirExport(null)
  }

  async function openProfile(appointment) {
    setProfileAppointment(appointment)
    setProfileResources([])
    setFhirExport(null)
    setProfileLoading(true)
    setError('')
    try {
      const result = await apiFetch(`/api/clinical/patients/${encodeURIComponent(appointment.patient_id)}/resources`, token)
      setProfileResources(Array.isArray(result.resources) ? result.resources : [])
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
      closeProfile()
    } finally {
      setProfileLoading(false)
    }
  }

  async function loadFhirExport() {
    if (!profileAppointment) return
    setProfileLoading(true)
    setError('')
    try {
      const result = await apiFetch(`/api/fhir/Patient/${encodeURIComponent(profileAppointment.patient_id)}/$export`, token)
      setFhirExport(result)
    } catch (requestError) {
      setError(apiErrorMessage(requestError, lang))
    } finally {
      setProfileLoading(false)
    }
  }

  const verifiedResources = profileResources.filter((item) => item.verification_state === 'S_VER' && item.is_current)

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-lockup"><span className="brand-mark"><Stethoscope size={21} aria-hidden="true" /></span><div><strong>MediTrust AI</strong><small>{ar ? 'بوابة الطبيب' : 'Physician portal'}</small></div></div>
        <div className="topbar-actions"><span className="user-chip"><span className="status-dot" />{ar ? 'طبيب' : 'Physician'}</span><button className="language-button" type="button" onClick={() => setLang(ar ? 'en' : 'ar')}><Languages size={16} aria-hidden="true" />{ar ? 'EN' : 'AR'}</button><button className="button button-quiet" onClick={onLogout}>{ar ? 'تسجيل الخروج' : 'Sign out'}</button></div>
      </header>
      <main className="dashboard">
        <div className="page-intro"><div><span className="eyebrow">{ar ? 'مساحة عمل آمنة' : 'SECURE WORKSPACE'}</span><h1>{ar ? 'مراجعة الطبيب' : 'Physician workspace'}</h1><p>{ar ? 'راجع الأدلة السريرية وفق الموافقة مع إبقاء القرار السريري بيد الطبيب.' : 'Review clinical evidence within consent scope. Clinical decisions remain with the physician.'}</p></div><button className="button button-secondary" onClick={refresh} disabled={loading}><RefreshCw size={16} className={loading ? 'spin' : ''} aria-hidden="true" />{ar ? 'تحديث البيانات' : 'Refresh data'}</button></div>

        {error && <div className="alert alert-error" role="alert"><AlertTriangle size={17} aria-hidden="true" />{error}</div>}
        {notice && <div className="alert alert-success" role="status"><Check size={17} aria-hidden="true" />{notice}</div>}
        {!approved && <div className="alert alert-warning" role="status"><ShieldCheck size={18} aria-hidden="true" />{ar ? 'حساب الطبيب غير معتمد بعد. لا يمكن تحميل بيانات المرضى أو مهام المراجعة.' : 'This physician account is not approved. Patient records and review tasks are unavailable.'}</div>}

        {approved && <>
          <section className="panel">
            <SectionHeading icon={ClipboardCheck} title={ar ? 'مهمة مراجعة المستندات' : 'Document review'} detail={ar ? 'تُعرض مهمة واحدة فقط في كل مرة.' : 'Only the current task is displayed at a time.'} />
            {loading ? <Skeleton className="skeleton-card" /> : !currentTask ? <div className="empty-state"><FileText size={24} aria-hidden="true" /><strong>{ar ? 'لا توجد مهام مراجعة مفتوحة' : 'No open review tasks'}</strong><span>{ar ? 'سيظهر المستند التالي بعد إرساله للمراجعة.' : 'The next document will appear when it is assigned for review.'}</span></div> : (
              <div className="review-layout">
                <div className="document-preview">
                  <div className="preview-toolbar"><span><FileText size={16} aria-hidden="true" />{ar ? 'معاينة المستند' : 'Document preview'}</span><span className="preview-lock"><ShieldCheck size={14} aria-hidden="true" />{ar ? 'بيانات محمية' : 'Protected'}</span></div>
                  <div className="preview-placeholder"><FileText size={34} aria-hidden="true" /><strong>{ar ? 'المعاينة غير متاحة من الواجهة الخلفية' : 'Preview not supplied by API'}</strong><span>{ar ? 'نقطة نهاية المراجعة لا تُرجع رابط الملف أو بياناته الثنائية.' : 'The review API does not return a document URL or file content.'}</span></div>
                </div>
                <div className="review-details">
                  <div className="review-meta"><span className="eyebrow">{ar ? 'مطلوب تدقيق بشري' : 'HUMAN REVIEW REQUIRED'}</span><ConfidenceBadge value={currentTask.confidence} lang={lang} /></div>
                  <h3>{currentResource?.resource_type || (ar ? 'حقل سريري مستخرج' : 'Extracted clinical field')}</h3>
                  <p className="muted">{currentTask.reason}</p>
                  <div className="field-card">
                    <span className="field-label">{ar ? 'السمة' : 'Attribute'}</span><strong>{currentData.attribute_key || '—'}</strong>
                    <span className="field-label">{ar ? 'القيمة المستخرجة' : 'Extracted value'}</span><strong className="field-value">{String(currentData.value ?? '—')}</strong>
                  </div>
                  {CRITICAL_ATTRIBUTES.has(currentData.attribute_key) && <div className="alert alert-warning compact"><AlertTriangle size={16} aria-hidden="true" />{ar ? `سمة حرجة (${currentData.attribute_key}) — يلزم تحقق الطبيب مهما كانت درجة الثقة.` : `Critical attribute (${currentData.attribute_key}) — physician verification is required at any confidence.`}</div>}
                  <div className="action-row">
                    <button className="button button-primary" disabled={busy !== '' || !currentResource?.id} onClick={() => reviewResource(currentResource?.id, 'accept_incoming')}><Check size={16} aria-hidden="true" />{ar ? 'قبول بعد المراجعة' : 'Accept after review'}</button>
                    {currentResource?.verification_state === 'S_CONF' && <button className="button button-secondary" disabled={busy !== ''} onClick={() => reviewResource(currentResource.id, 'keep_verified')}>{ar ? 'الإبقاء على الموثق' : 'Keep verified'}</button>}
                  </div>
                  <label className="form-field disabled-action">{ar ? 'القيمة المصححة بواسطة الطبيب' : 'Physician-corrected value'}
                    <input value={correctedValue} onChange={(event) => setCorrectedValue(event.target.value)} disabled aria-describedby="correction-note" />
                  </label>
                  <p className="integration-note" id="correction-note">{ar ? 'التعديل والرفض غير مدعومان في نقطة نهاية المراجعة الحالية؛ لم يتم إرسال تغيير غير مدعوم.' : 'The current review API does not accept corrections or rejection decisions; no unsupported change was sent.'}</p>
                  {!currentResource?.id && <p className="integration-note">{ar ? 'لم تُرجع الواجهة الخلفية مورداً قابلاً للمراجعة لهذه المهمة.' : 'The API did not return a reviewable resource for this task.'}</p>}
                  <div className="queue-position"><span>{ar ? 'المهام المفتوحة' : 'Open tasks'}: {reviewItems.length}</span><span>{ar ? 'المعروض' : 'Showing'} 1 / {reviewItems.length}</span></div>
                </div>
              </div>
            )}
          </section>

          <section className="panel">
            <SectionHeading icon={AlertTriangle} title={ar ? 'حل التعارضات' : 'Conflict resolution'} detail={ar ? 'حقائق متعارضة للمراجعة البشرية؛ لا تُحسم تلقائياً.' : 'Contradictory facts remain pending for human review.'} />
            {loading ? <Skeleton className="skeleton-line" /> : !activeConflict ? <div className="empty-state compact-empty">{ar ? 'لا توجد تعارضات مفتوحة ضمن نطاق الموافقة.' : 'No open conflicts are available within the active consent scope.'}</div> : (
              <div className="conflict-card">
                {conflictError && <div className="alert alert-error compact" role="alert">{conflictError}</div>}
                <div className="conflict-header"><strong>{activeConflict.resource?.resource?.attribute_key || (ar ? 'سمة سريرية' : 'Clinical attribute')}</strong><span className="badge badge-alert">S_CONF · {conflicts.length} {ar ? 'مفتوح' : 'open'}</span></div>
                <div className="compare-grid">
                  <div className="compare-value"><span>{ar ? 'القيمة الموثقة' : 'Verified value'}</span><strong>{String(verifiedConflict?.resource?.value ?? (ar ? 'غير متاحة' : 'Unavailable'))}</strong><small>{ar ? 'المصدر غير متاح في استجابة API' : 'Provenance not included in API response'}</small></div>
                  <div className="compare-divider"><ChevronLeft size={17} aria-hidden="true" /><ChevronRight size={17} aria-hidden="true" /></div>
                  <div className="compare-value compare-incoming"><span>{ar ? 'القيمة الواردة' : 'Incoming value'}</span><strong>{String(activeConflict.resource?.resource?.value ?? '—')}</strong><small>{ar ? 'المصدر غير متاح في استجابة API' : 'Provenance not included in API response'}</small></div>
                </div>
                <div className="action-row">
                  <button className="button button-secondary" disabled={busy !== ''} onClick={() => reviewResource(activeConflict.resource?.id, 'keep_verified')}>{ar ? 'الإبقاء على الموثق' : 'Keep verified'}</button>
                  <button className="button button-primary" disabled={busy !== ''} onClick={() => reviewResource(activeConflict.resource?.id, 'accept_incoming')}>{ar ? 'استبدال بالوارد' : 'Replace with incoming'}</button>
                  <span className="integration-note">{ar ? 'التجاوز اليدوي غير متاح عبر الواجهة الخلفية.' : 'Manual override is not supported by the current API.'}</span>
                </div>
              </div>
            )}
          </section>

          <section className="panel">
            <SectionHeading icon={HeartPulse} title={ar ? 'المواعيد' : 'Appointments'} detail={ar ? 'المواعيد المطلوبة والمقبولة والمكتملة.' : 'Requested, accepted, and completed appointments.'} />
            {loading ? <Skeleton className="skeleton-card" /> : appointments.length === 0 ? <div className="empty-state compact-empty">{ar ? 'لا توجد مواعيد.' : 'No appointments found.'}</div> : (
              <div className="appointment-list">{appointments.map((appointment) => (
                <article className="appointment-row" key={appointment.id}>
                  <div className="appointment-main"><span className={`status-pill status-${String(appointment.status).toLowerCase()}`}>{appointment.status}</span><span>{ar ? 'مريض' : 'Patient'} · {String(appointment.patient_id).slice(-8)}</span><small>{ar ? 'فترة' : 'Slot'} · {String(appointment.slot_id).slice(-8)}</small></div>
                  <div className="action-row">
                    {(appointment.status === 'Requested' || appointment.status === 'Accepted') && <button className="button button-secondary button-small" onClick={() => openProfile(appointment)}>{ar ? 'عرض السجل المصرح' : 'View consented record'}</button>}
                    {appointment.status === 'Requested' && <>
                      <button className="button button-primary button-small" disabled={busy === appointment.id} onClick={() => decideAppointment(appointment.id, 'accept')}>{ar ? 'قبول' : 'Accept'}</button>
                      <button className="button button-danger button-small" disabled={busy === appointment.id} onClick={() => decideAppointment(appointment.id, 'reject')}>{ar ? 'رفض' : 'Reject'}</button>
                    </>}
                    {appointment.status === 'Accepted' && <button className="button button-primary button-small" disabled={busy === appointment.id} onClick={() => completeAppointment(appointment.id)}>{ar ? 'إكمال الموعد' : 'Complete appointment'}</button>}
                  </div>
                </article>
              ))}</div>
            )}
          </section>

          <section className="panel chat-limitation">
            <SectionHeading icon={HeartPulse} title={ar ? 'محادثة المريض' : 'Patient chat'} detail={ar ? 'محادثة مباشرة أثناء الموعد النشط.' : 'Real-time messaging during active appointments.'} />
            <div className="alert alert-warning compact"><AlertTriangle size={16} aria-hidden="true" />{ar ? 'واجهة WebSocket الحالية تتطلب ترويسة Authorization، ولا يستطيع متصفح الويب تعيينها بأمان. لم يتم تمرير JWT في عنوان URL.' : 'The backend WebSocket requires an Authorization header, which browser WebSocket APIs cannot set. The JWT is not sent in a URL.'}</div>
          </section>
        </>}
      </main>

      {profileAppointment && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) closeProfile() }}>
        <section className="profile-modal" role="dialog" aria-modal="true" aria-labelledby="profile-title">
          <div className="modal-heading"><div><span className="eyebrow">{ar ? 'موافقة الموعد المؤقتة' : 'TEMPORARY APPOINTMENT CONSENT'}</span><h2 id="profile-title">{ar ? 'ملف المريض الموثق' : 'Verified patient profile'}</h2></div><button className="icon-button" onClick={closeProfile} aria-label={ar ? 'إغلاق' : 'Close'}>×</button></div>
          <p className="muted">{ar ? 'يُحمّل السجل من الخادم بعد التحقق من الموافقة. تُعرض الحقائق الموثقة الحالية فقط.' : 'Records load only after server-side consent verification. Only current verified facts are shown.'}</p>
          {profileLoading ? <Skeleton className="skeleton-card" /> : <>
            <div className="verified-profile-list">{verifiedResources.length === 0 ? <div className="empty-state compact-empty">{ar ? 'لا توجد حقائق موثقة حالية.' : 'No current verified facts.'}</div> : verifiedResources.map((item) => (
              <div className="verified-profile-item" key={item.id}><span>{item.resource?.attribute_key || item.resource_type}</span><strong>{String(item.resource?.value ?? '—')}</strong><span className="badge badge-success"><ShieldCheck size={13} aria-hidden="true" />S_VER</span></div>
            ))}</div>
            <div className="modal-actions"><button className="button button-secondary" onClick={loadFhirExport}>{ar ? 'تحميل تصدير FHIR R4' : 'Load FHIR R4 export'}</button></div>
            {fhirExport && <pre className="fhir-output">{JSON.stringify(fhirExport, null, 2)}</pre>}
          </>}
        </section>
      </div>}
    </div>
  )
}
