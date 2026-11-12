#include "device_identity.h"

#include <ESP.h>

#include "app_config.h"

namespace yilian {
namespace {
String g_device_id;
}

const String& deviceId() {
  if (g_device_id.isEmpty()) {
    const uint64_t chip_id = ESP.getEfuseMac();
    char suffix[13] = {0};
    snprintf(suffix, sizeof(suffix), "%04X%08X",
             static_cast<uint16_t>(chip_id >> 32),
             static_cast<uint32_t>(chip_id));
    g_device_id = String(YILIAN_DEVICE_PREFIX) + "-" + suffix;
    g_device_id.toLowerCase();
  }
  return g_device_id;
}

String defaultApSsid() {
  String configured(YILIAN_AP_SSID);
  if (configured.length() > 0 && configured != "YilianSense-Setup") {
    return configured;
  }
  const String& id = deviceId();
  return String("YilianSense-") + id.substring(id.length() - 6);
}
}  // namespace yilian
