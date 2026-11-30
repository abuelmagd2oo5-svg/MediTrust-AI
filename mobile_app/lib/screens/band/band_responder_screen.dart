import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../core/api_client.dart';

class BandResponderScreen extends StatefulWidget {
  const BandResponderScreen({
    super.key,
    required this.api,
    required this.arabic,
    required this.responderMode,
  });

  final ApiClient api;
  final bool arabic;
  final bool responderMode;

  @override
  State<BandResponderScreen> createState() => _BandResponderScreenState();
}

class _BandResponderScreenState extends State<BandResponderScreen> {
  final tagUid = TextEditingController();
  final bandId = TextEditingController();
  String status = '';
  bool loading = false;

  @override
  void dispose() {
    tagUid.dispose();
    bandId.dispose();
    super.dispose();
  }

  Future<void> pair() async {
    setState(() => loading = true);
    try {
      final result = await widget.api.pairBand(tagUid.text.trim());
      setState(() => status = 'Band ${result['band_id']} paired');
    } catch (_) {
      setState(
        () => status = widget.arabic
            ? 'تعذر إقران السوار'
            : 'Band pairing failed',
      );
    } finally {
      setState(() => loading = false);
    }
  }

  Future<void> lost() async {
    setState(() => loading = true);
    try {
      await widget.api.lostBand(bandId.text.trim());
      setState(
        () => status = widget.arabic
            ? 'تم حظر السوار المفقود'
            : 'Lost band blocklisted',
      );
    } catch (_) {
      setState(
        () => status = widget.arabic
            ? 'تعذر حظر السوار'
            : 'Could not blocklist band',
      );
    } finally {
      setState(() => loading = false);
    }
  }

  Future<void> cacheResponderData() async {
    setState(() => loading = true);
    try {
      final keys = await widget.api.responderKeys();
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(
        'meditrust.responder_key_pem',
        (keys['public_key_pem'] ?? '').toString(),
      );
      await prefs.setString(
        'meditrust.responder_epoch',
        (keys['epoch_number'] ?? '').toString(),
      );
      setState(
        () => status = widget.arabic
            ? 'تم تحديث مفاتيح الاستجابة دون اتصال'
            : 'Responder keys cached offline',
      );
    } catch (_) {
      setState(
        () => status = widget.arabic
            ? 'لا تتوفر مفاتيح الاستجابة محلياً'
            : 'Responder keys unavailable',
      );
    } finally {
      setState(() => loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final ar = widget.arabic;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(
                  widget.responderMode
                      ? (ar
                            ? 'وضع المستجيب دون اتصال'
                            : 'Offline Responder Mode')
                      : (ar
                            ? 'إدارة سوار MediTrust'
                            : 'MediTrust Band Manager'),
                  style: const TextStyle(
                    fontSize: 20,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  ar
                      ? 'المعايرة والأمان: NFC NTAG215 أو BLE، التوقيع والإثبات والتشفير يحقّقون قبل كشف البيانات.'
                      : 'Safety: NFC NTAG215/BLE is used only after signature, expiry, blocklist, and decryption checks.',
                ),
              ],
            ),
          ),
        ),
        if (!widget.responderMode) ...[
          TextField(
            controller: tagUid,
            decoration: const InputDecoration(
              labelText: 'TAG UID (14 hex characters)',
            ),
          ),
          FilledButton(
            onPressed: loading ? null : pair,
            child: Text(
              ar ? 'إقران سوار MediTrust-Band' : 'Pair MediTrust-Band',
            ),
          ),
          TextField(
            controller: bandId,
            decoration: const InputDecoration(labelText: 'Band ID'),
          ),
          FilledButton(
            onPressed: loading ? null : lost,
            child: Text(
              ar ? 'الإبلاغ كـ مفقود وحظره' : 'Report lost and blocklist',
            ),
          ),
          const SizedBox(height: 12),
        ],
        if (widget.responderMode)
          FilledButton.icon(
            onPressed: loading ? null : cacheResponderData,
            icon: const Icon(Icons.sync),
            label: Text(
              ar
                  ? 'تخزين مفاتيح الاستجابة والمحظورين'
                  : 'Cache responder keys and blocklist',
            ),
          ),
        if (status.isNotEmpty)
          Card(
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Text(status),
            ),
          ),
      ],
    );
  }
}
