export const API_BASE = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '')
export const SESSION_KEY = 'meditrust_session'

export async function apiFetch(path, token, options = {}) {
  let response
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...options.headers,
      },
    })
  } catch {
    throw new Error('api_unavailable')
  }

  const contentType = response.headers.get('content-type') || ''
  const body = response.status === 204
    ? null
    : contentType.includes('application/json')
      ? await response.json()
      : await response.text()

  if (!response.ok) {
    const code = body?.error?.code || body?.detail || `http_${response.status}`
    throw new Error(typeof code === 'string' ? code : `http_${response.status}`)
  }
  return body
}

export function apiErrorMessage(error, lang) {
  const messages = {
    api_unavailable: {
      en: 'The API is unavailable. Check that the backend is running.',
      ar: 'الخادم غير متاح. تحقق من تشغيل الواجهة الخلفية.',
    },
    approved_physician_required: {
      en: 'This physician account is awaiting approval.',
      ar: 'حساب الطبيب بانتظار الموافقة.',
    },
    patient_consent_required: {
      en: 'Active patient consent is required for this record.',
      ar: 'يلزم وجود موافقة نشطة من المريض للوصول إلى هذا السجل.',
    },
    patient_access_denied: {
      en: 'Access to this patient record was denied.',
      ar: 'تم رفض الوصول إلى سجل هذا المريض.',
    },
    invalid_credentials: {
      en: 'The email or password is incorrect.',
      ar: 'البريد الإلكتروني أو كلمة المرور غير صحيحة.',
    },
    forbidden_role: {
      en: 'This account does not have permission for this action.',
      ar: 'هذا الحساب غير مخول لتنفيذ هذا الإجراء.',
    },
  }
  const code = error instanceof Error ? error.message : 'request_failed'
  return messages[code]?.[lang] || (lang === 'ar' ? `تعذر إكمال الطلب (${code}).` : `Request failed (${code}).`)
}
