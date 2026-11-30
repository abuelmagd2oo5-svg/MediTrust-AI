import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:dio/dio.dart';

import '../../core/api_client.dart';

class PatientFeaturesScreen extends StatefulWidget {
  const PatientFeaturesScreen({
    super.key,
    required this.api,
    required this.arabic,
    required this.patientId,
  });

  final ApiClient api;
  final bool arabic;
  final String patientId;

  @override
  State<PatientFeaturesScreen> createState() => _PatientFeaturesScreenState();
}

class _PatientFeaturesScreenState extends State<PatientFeaturesScreen> {
  final nationalId = TextEditingController();
  List<dynamic> physicians = [];
  List<dynamic> consents = [];
  List<dynamic> dependents = [];
  List<dynamic> emergencyContacts = [];
  Map<String, dynamic>? fhir;
  String chat = '';
  String assistantReply = '';
  bool loading = false;

  @override
  void initState() {
    super.initState();
    load();
  }

  @override
  void dispose() {
    nationalId.dispose();
    super.dispose();
  }

  Future<void> load() async {
    setState(() => loading = true);
    try {
      final results = await Future.wait([
        widget.api.physicians(),
        widget.api.consents(),
        widget.api.dependents(),
        widget.api.emergencyContacts(),
        widget.api.fhirExport(widget.patientId),
      ]);
      setState(() {
        physicians = results[0] as List<dynamic>;
        consents = results[1] as List<dynamic>;
        dependents = results[2] as List<dynamic>;
        emergencyContacts = results[3] as List<dynamic>;
        fhir = results[4] as Map<String, dynamic>;
      });
    } catch (_) {
      // A missing optional backend resource must not block the profile shell.
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  Future<void> uploadDocument() async {
    final file = await ImagePicker().pickImage(source: ImageSource.gallery);
    if (file == null) return;
    setState(() => loading = true);
    try {
      final bytes = await file.readAsBytes();
      final form = FormData.fromMap({
        'patient_id': widget.patientId,
        'file': MultipartFile.fromBytes(bytes, filename: file.name),
      });
      await widget.api.dio.post('/api/documents', data: form);
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              widget.arabic
                  ? 'تم رفع المستند؛ قيد استخراج VLM'
                  : 'Document uploaded; VLM extraction in progress',
            ),
          ),
        );
      }
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              widget.arabic ? 'تعذر رفع المستند' : 'Document upload failed',
            ),
          ),
        );
      }
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  Future<void> submitNationalId() async {
    if (nationalId.text.trim().length != 14) return;
    try {
      await widget.api.idCheck(widget.patientId, nationalId.text.trim());
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              widget.arabic
                  ? 'تم إرسال الهوية؛ ثقة 99%'
                  : 'National ID submitted; 99% confidence gate',
            ),
          ),
        );
      }
    } catch (_) {}
  }

  Future<void> sendAssistant() async {
    if (chat.trim().isEmpty) return;
    try {
      final reply = await widget.api.assistant(chat.trim());
      setState(
        () => assistantReply = (reply['reply'] ?? reply['message'] ?? '')
            .toString(),
      );
    } catch (_) {
      setState(
        () => assistantReply = widget.arabic
            ? 'تعذر الاتصال بمساعد التخصص'
            : 'Unable to reach the specialty assistant',
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final ar = widget.arabic;
    return RefreshIndicator(
      onRefresh: load,
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          if (loading) const LinearProgressIndicator(),
          Card(
            color: const Color(0xFFE11D48).withValues(alpha: 0.08),
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Text(
                ar
                    ? 'تنبيه عاجل: قدّم المستندات للعناية الطبية البشرية. لا يتم تقديم تشخيص نهائي.'
                    : 'Urgent-care disclaimer: seek appropriate human care. No final diagnosis is provided.',
                style: const TextStyle(
                  color: Color(0xFFE11D48),
                  fontWeight: FontWeight.bold,
                ),
              ),
            ),
          ),
          const SizedBox(height: 8),
          TextField(
            controller: nationalId,
            keyboardType: TextInputType.number,
            decoration: InputDecoration(
              labelText: widget.arabic
                  ? 'الرقم القومي المصري'
                  : 'Egyptian National ID',
              suffixText: '99%',
            ),
          ),
          FilledButton.icon(
            onPressed: submitNationalId,
            icon: const Icon(Icons.badge),
            label: Text(
              widget.arabic ? 'التحقق من الهوية' : 'Submit National ID',
            ),
          ),
          FilledButton.icon(
            onPressed: uploadDocument,
            icon: const Icon(Icons.upload_file),
            label: Text(ar ? 'رفع صورة أو PDF' : 'Upload image or PDF'),
          ),
          const SizedBox(height: 12),
          Text(
            ar ? 'الأطباء المعتمدون' : 'Approved physicians',
            style: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
          ),
          for (final item in physicians)
            Card(
              child: ListTile(
                leading: const Icon(Icons.medical_services),
                title: Text('${item['name'] ?? item['user_name'] ?? ''}'),
                subtitle: Text('${item['specialty'] ?? ''}'),
              ),
            ),
          Text(
            ar ? 'الموافقات المؤقتة' : 'Temporary consents',
            style: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
          ),
          for (final item in consents)
            Card(
              child: ListTile(
                title: Text('${item['consent_type'] ?? item['status'] ?? ''}'),
                trailing: const Icon(Icons.check_circle, color: Colors.teal),
              ),
            ),
          Text(
            ar ? 'المعالون وجهات الطوارئ' : 'Dependents and emergency contacts',
            style: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
          ),
          for (final item in [...dependents, ...emergencyContacts])
            Card(
              child: ListTile(
                title: Text(
                  '${item['relationship_label'] ?? item['contact_name'] ?? ''}',
                ),
                subtitle: Text(
                  '${item['phone_number'] ?? item['dependent_user_id'] ?? ''}',
                ),
              ),
            ),
          Card(
            child: ExpansionTile(
              title: Text(ar ? 'تصدير FHIR JSON' : 'FHIR JSON export'),
              children: [
                Padding(
                  padding: const EdgeInsets.all(12),
                  child: SelectableText(
                    const JsonEncoder.withIndent('  ')
                        .convert(fhir ?? {'status': 'No data'}),
                  ),
                ),
              ],
            ),
          ),
          TextField(
            onChanged: (value) => chat = value,
            decoration: InputDecoration(
              labelText: ar
                  ? 'اسأل مساعد التخصص'
                  : 'Ask the specialty assistant',
              prefixIcon: const Icon(Icons.chat),
            ),
          ),
          FilledButton(
            onPressed: sendAssistant,
            child: Text(ar ? 'إرسال' : 'Send'),
          ),
          if (assistantReply.isNotEmpty)
            Card(
              child: Padding(
                padding: const EdgeInsets.all(12),
                child: Text(assistantReply),
              ),
            ),
        ],
      ),
    );
  }
}
