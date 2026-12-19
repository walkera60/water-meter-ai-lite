#pragma once

// AI Thinker ESP32-CAM image archive. SD_MMC runs in one-bit mode so GPIO4
// remains available for the onboard flash LED (D1 is unused in one-bit mode).
#include <Arduino.h>
#include <FS.h>
#define protected public
#include <SD_MMC.h>
#undef protected
#include <esp_vfs_fat.h>
#include <esp_http_server.h>
#include <esp_camera.h>
#include <driver/sdmmc_host.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/queue.h>
#include <esp_heap_caps.h>
#include <time.h>
#include <functional>
#include <new>

namespace water_meter_sd {

static constexpr char FIRMWARE_VERSION[] = "2.0.7";

// The ESPHome Arduino build uses CONFIG_FATFS_LFN_NONE. Keep each filesystem
// component FAT 8.3 compatible instead of adding long-filename support.
static constexpr char ROOT[] = "/WATERMTR";
static constexpr char INDEX[] = "/WATERMTR/INDEX.CSV";
static constexpr char INDEX_TMP[] = "/WATERMTR/INDEX.TMP";
static constexpr char INDEX_BAK[] = "/WATERMTR/INDEX.BAK";
static constexpr char META[] = "/WATERMTR/META.DAT";
static constexpr char META_TMP[] = "/WATERMTR/META.TMP";
static constexpr char META_BAK[] = "/WATERMTR/META.BAK";
static constexpr uint64_t FIFO_TEST_LIMIT_BYTES = 4000;
static constexpr char GALLERY_PORT[] = "8081";
static constexpr uint32_t MAX_GALLERY_ITEMS = 100;

struct Stats {
  bool available{false};
  bool mounted{false};
  bool overwrite_active{true};
  bool formatting{false};
  uint64_t capacity{0};
  uint64_t used{0};
  uint64_t free{0};
  uint32_t count{0};
  String oldest;
  String newest;
  uint32_t last_write_epoch{0};
  uint32_t overwrite_count{0};
  uint8_t card_type{0};
  bool archive_root_exists{false};
  String error{"not initialized"};
};

struct Record {
  String path;
  uint32_t size{0};
  size_t next{0};
};

static Stats stats;
static size_t head_offset{0};
static size_t tail_offset{0};
static uint64_t indexed_bytes{0};
static httpd_handle_t gallery_server{nullptr};
static SemaphoreHandle_t sd_mutex{nullptr};
static TaskHandle_t sd_init_task{nullptr};
static QueueHandle_t save_queue{nullptr};
static constexpr UBaseType_t SAVE_QUEUE_DEPTH = 3;
static constexpr size_t MAX_QUEUED_JPEG_BYTES = 700'000;
static portMUX_TYPE save_state_mux = portMUX_INITIALIZER_UNLOCKED;
static volatile uint32_t queued_saves{0};
static volatile bool save_worker_busy{false};
static volatile uint32_t save_failures{0};
static volatile uint32_t save_queue_drops{0};
static volatile float led_level{0.50f};
static volatile int exposure_compensation{0};
static volatile int gain_ceiling{3};  // GAINCEILING_16X
static volatile bool led_is_active{false};
static volatile uint32_t filename_sequence{0};

struct SaveJob { uint8_t *data; size_t length; uint32_t epoch; };

inline bool take_sd_lock(TickType_t wait = pdMS_TO_TICKS(2500)) {
  return sd_mutex && xSemaphoreTake(sd_mutex, wait) == pdTRUE;
}

inline bool valid_jpeg_bytes(const uint8_t *data, size_t length) {
  return data && length >= 4 && data[0] == 0xFF && data[1] == 0xD8 &&
         data[length - 2] == 0xFF && data[length - 1] == 0xD9;
}

inline bool valid_jpeg_file(const String &path, size_t expected_size = 0) {
  File f = SD_MMC.open(path, FILE_READ);
  if (!f) return false;
  const size_t size = f.size();
  uint8_t first[2]{}, last[2]{};
  const bool ok = size >= 4 && (!expected_size || size == expected_size) &&
    f.read(first, sizeof(first)) == sizeof(first) && f.seek(size - 2) &&
    f.read(last, sizeof(last)) == sizeof(last) && first[0] == 0xFF && first[1] == 0xD8 &&
    last[0] == 0xFF && last[1] == 0xD9;
  f.close();
  return ok;
}

inline bool safe_archive_path(const String &path) {
  return path.startsWith(String(ROOT) + "/") && path.indexOf("..") < 0 &&
         path.indexOf('\\') < 0 && (path.endsWith(".JPG") || path.endsWith(".jpg"));
}

inline uint32_t utc_epoch(int year, int month, int day, int hour, int minute, int second) {
  year -= month <= 2;
  const int era = (year >= 0 ? year : year - 399) / 400;
  const unsigned year_of_era = static_cast<unsigned>(year - era * 400);
  const int adjusted_month = month + (month > 2 ? -3 : 9);
  const unsigned day_of_year = static_cast<unsigned>((153 * adjusted_month + 2) / 5 + day - 1);
  const unsigned day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
  const int64_t days = static_cast<int64_t>(era) * 146097 + day_of_era - 719468;
  const int64_t stamp = days * 86400 + hour * 3600 + minute * 60 + second;
  return stamp > 0 ? static_cast<uint32_t>(stamp) : 0;
}

inline bool mkdirs(const String &path) {
  String current;
  for (size_t i = 1; i < path.length(); ++i) {
    if (path[i] != '/') continue;
    current = path.substring(0, i);
    if (current.length() && !SD_MMC.exists(current) && !SD_MMC.mkdir(current)) return false;
  }
  return true;
}

inline bool read_record(size_t offset, Record &record) {
  File f = SD_MMC.open(INDEX, FILE_READ);
  if (!f || offset >= f.size() || !f.seek(offset)) return false;
  String line = f.readStringUntil('\n');
  record.next = f.position();
  f.close();
  int comma = line.lastIndexOf(',');
  if (comma < 1) return false;
  record.path = line.substring(0, comma);
  record.size = static_cast<uint32_t>(line.substring(comma + 1).toInt());
  return safe_archive_path(record.path) && record.size > 0;
}

inline bool write_meta() {
  File f = SD_MMC.open(META_TMP, FILE_WRITE);
  if (!f) return false;
  f.printf("%u,%u,%u,%llu,%u,%u,%s\n", static_cast<unsigned>(head_offset),
           static_cast<unsigned>(tail_offset), static_cast<unsigned>(stats.count),
           static_cast<unsigned long long>(indexed_bytes), static_cast<unsigned>(stats.last_write_epoch),
           static_cast<unsigned>(stats.overwrite_count), stats.newest.c_str());
  f.flush();
  f.close();
  SD_MMC.remove(META_BAK);
  const bool had_meta = SD_MMC.exists(META);
  if (had_meta && !SD_MMC.rename(META, META_BAK)) return false;
  if (!SD_MMC.rename(META_TMP, META)) {
    if (had_meta) SD_MMC.rename(META_BAK, META);
    return false;
  }
  if (had_meta) SD_MMC.remove(META_BAK);
  return true;
}

inline void refresh_space() {
  stats.capacity = SD_MMC.totalBytes();
  stats.used = SD_MMC.usedBytes();
  stats.free = stats.capacity > stats.used ? stats.capacity - stats.used : 0;
}

inline bool read_meta() {
  if (!SD_MMC.exists(INDEX) && SD_MMC.exists(INDEX_BAK))
    SD_MMC.rename(INDEX_BAK, INDEX);
  const auto try_file = [&](const String &path) -> bool {
    File f = SD_MMC.open(path, FILE_READ);
    if (!f) return false;
    String line = f.readStringUntil('\n');
    f.close();
    unsigned long long bytes = 0;
    unsigned head = 0, tail = 0, count = 0;
    unsigned last_write = 0, overwritten = 0;
    char newest[192]{};
    const int fields = sscanf(line.c_str(), "%u,%u,%u,%llu,%u,%u,%191[^\n]",
                              &head, &tail, &count, &bytes, &last_write, &overwritten, newest);
    if (fields < 4) return false;
    File index = SD_MMC.open(INDEX, FILE_READ);
    if (!index || tail > index.size() || head > tail) {
      if (index) index.close();
      return false;
    }
    index.close();
    head_offset = head;
    tail_offset = tail;
    stats.count = count;
    indexed_bytes = bytes;
    if (fields >= 6) {
      stats.last_write_epoch = last_write;
      stats.overwrite_count = overwritten;
    }
    if (fields >= 7 && safe_archive_path(String(newest))) stats.newest = newest;
    return true;
  };
  if (try_file(META)) {
    SD_MMC.remove(META_BAK);
    return true;
  }
  const String meta_backup = META_BAK;
  if (!try_file(meta_backup)) return false;
  SD_MMC.remove(META);
  SD_MMC.rename(meta_backup, META);
  return true;
}

inline bool compact_index_if_needed() {
  if (head_offset <= 64 * 1024 || head_offset <= tail_offset / 2) return true;
  const String tmp = INDEX_TMP;
  const String bak = INDEX_BAK;
  SD_MMC.remove(tmp);
  SD_MMC.remove(bak);
  File src = SD_MMC.open(INDEX, FILE_READ);
  File dst = SD_MMC.open(tmp, FILE_WRITE);
  if (!src || !dst || !src.seek(head_offset)) {
    if (src) src.close();
    if (dst) dst.close();
    SD_MMC.remove(tmp);
    return false;
  }
  uint32_t rows = 0;
  while (src.position() < tail_offset && rows < stats.count) {
    String line = src.readStringUntil('\n');
    if (line.isEmpty()) break;
    const size_t written = dst.printf("%s\n", line.c_str());
    if (written != line.length() + 1) break;
    rows++;
  }
  const bool complete = rows == stats.count;
  dst.flush();
  dst.close();
  src.close();
  if (!complete) {
    SD_MMC.remove(tmp);
    return false;
  }
  if (!SD_MMC.rename(INDEX, bak)) {
    SD_MMC.remove(tmp);
    return false;
  }
  if (!SD_MMC.rename(tmp, INDEX)) {
    SD_MMC.rename(bak, INDEX);
    return false;
  }
  SD_MMC.remove(bak);
  head_offset = 0;
  File compacted = SD_MMC.open(INDEX, FILE_READ);
  if (!compacted) return false;
  tail_offset = compacted.size();
  compacted.close();
  return true;
}

inline bool remove_oldest() {
  Record record;
  if (stats.count == 0 || !read_record(head_offset, record)) return false;
  if (!safe_archive_path(record.path)) return false;
  if (SD_MMC.exists(record.path) && !SD_MMC.remove(record.path)) return false;
  head_offset = record.next;
  stats.count--;
  stats.overwrite_count++;
  indexed_bytes = indexed_bytes >= record.size ? indexed_bytes - record.size : 0;
  stats.oldest = "";
  if (stats.count) {
    Record next;
    if (read_record(head_offset, next) && SD_MMC.exists(next.path)) stats.oldest = next.path;
  }
  compact_index_if_needed();
  return write_meta();
}

template <typename FreeBytes, typename RemoveOldest>
inline bool ensure_fifo_reserve(uint64_t capacity, uint32_t image_size,
                                FreeBytes free_bytes, RemoveOldest remove_oldest_fn) {
  const uint64_t reserve = capacity / 20;  // Same reserve loop for production and diagnostic runs.
  while (free_bytes() < reserve + image_size) {
    if (!remove_oldest_fn()) return false;
  }
  return true;
}

inline bool make_room(uint32_t image_size) {
  const bool ok = ensure_fifo_reserve(stats.capacity, image_size,
      []() -> uint64_t { refresh_space(); return stats.free; },
      []() -> bool { const bool removed = remove_oldest(); refresh_space(); return removed; });
  if (!ok) stats.error = "cannot free SD space while preserving 5% reserve";
  return ok;
}

// Only this randomly named test directory is touched by the protected endpoint.
inline bool run_fifo_self_test(String &result) {
  if (!stats.available || !take_sd_lock(pdMS_TO_TICKS(1000))) return false;
  if (save_worker_busy || queued_saves > 0 || (save_queue && uxQueueMessagesWaiting(save_queue) > 0)) {
    xSemaphoreGive(sd_mutex);
    result = "{\"ok\":false,\"error\":\"production SD save queue is active\",\"production_archive_touched\":false}";
    return false;
  }
  const uint32_t id = static_cast<uint32_t>(esp_random()) & 0xFFFFFF;
  char dirname[24], index_path[40], protected_path[40];
  snprintf(dirname, sizeof(dirname), "/WATERMTR/T%06X", static_cast<unsigned>(id));
  snprintf(index_path, sizeof(index_path), "%s/INDEX.CSV", dirname);
  snprintf(protected_path, sizeof(protected_path), "%s/KEEP.TXT", dirname);
  const String root(dirname), index_name(index_path), protected_name(protected_path);
  bool ok = SD_MMC.mkdir(root);
  if (ok) {
    File foreign = SD_MMC.open(protected_name, FILE_WRITE);
    ok = foreign && foreign.print("WMAI FIFO TEST PROTECTED") == 24;
    if (foreign) foreign.close();
  }
  uint64_t artificial_used = 0;
  auto append_record = [&](const String &path, uint32_t size) -> bool {
    File idx = SD_MMC.open(index_name, FILE_APPEND);
    if (!idx) return false;
    const size_t n = idx.printf("%s,%u\n", path.c_str(), static_cast<unsigned>(size));
    idx.flush(); idx.close();
    return n == path.length() + 2 + String(static_cast<unsigned>(size)).length();
  };
  auto create_test_jpeg = [&](uint32_t sequence) -> bool {
    char name[16]; snprintf(name, sizeof(name), "/%06u.JPG", static_cast<unsigned>(sequence));
    const String path = root + name;
    String partial = path; partial.remove(partial.length() - 3); partial += "TMP";
    File f = SD_MMC.open(partial, FILE_WRITE);
    if (!f) return false;
    uint8_t bytes[1000]{}; bytes[0] = 0xFF; bytes[1] = 0xD8; bytes[998] = 0xFF; bytes[999] = 0xD9;
    const bool wrote = f.write(bytes, sizeof(bytes)) == sizeof(bytes); f.flush(); f.close();
    if (!wrote || !valid_jpeg_file(partial, sizeof(bytes)) || !SD_MMC.rename(partial, path)) {
      SD_MMC.remove(partial); return false;
    }
    if (!append_record(path, sizeof(bytes))) { SD_MMC.remove(path); return false; }
    artificial_used += sizeof(bytes);
    return true;
  };
  if (ok) ok = create_test_jpeg(1) && create_test_jpeg(2) && create_test_jpeg(3);
  auto free_test = [&]() -> uint64_t {
    return artificial_used < FIFO_TEST_LIMIT_BYTES ? FIFO_TEST_LIMIT_BYTES - artificial_used : 0;
  };
  auto remove_test_oldest = [&]() -> bool {
    File idx = SD_MMC.open(index_name, FILE_READ);
    if (!idx) return false;
    String first = idx.readStringUntil('\n');
    String rest = idx.readString();
    idx.close();
    const int comma = first.lastIndexOf(',');
    if (comma <= 0) return false;
    const String path = first.substring(0, comma);
    const uint32_t size = static_cast<uint32_t>(first.substring(comma + 1).toInt());
    if (!path.startsWith(root + "/") || !path.endsWith(".JPG") || !size || !SD_MMC.exists(path) || !SD_MMC.remove(path)) return false;
    String temp_index = index_name; temp_index.remove(temp_index.length() - 3); temp_index += "TMP";
    SD_MMC.remove(temp_index);
    File out = SD_MMC.open(temp_index, FILE_WRITE);
    if (!out) return false;
    const size_t n = out.print(rest); out.flush(); out.close();
    if (n != rest.length() || !SD_MMC.remove(index_name) || !SD_MMC.rename(temp_index, index_name)) return false;
    artificial_used = artificial_used >= size ? artificial_used - size : 0;
    return true;
  };
  const bool fifo_ok = ok && ensure_fifo_reserve(FIFO_TEST_LIMIT_BYTES, 1000, free_test, remove_test_oldest)
      && create_test_jpeg(4);
  bool saw_newest = false, saw_oldest_removed = false, saw_protected = false, index_ok = false;
  if (fifo_ok) {
    saw_oldest_removed = !SD_MMC.exists(root + "/000001.JPG");
    saw_newest = SD_MMC.exists(root + "/000002.JPG") && SD_MMC.exists(root + "/000003.JPG") && SD_MMC.exists(root + "/000004.JPG");
    File foreign = SD_MMC.open(protected_name, FILE_READ);
    saw_protected = foreign && foreign.size() == 24; if (foreign) foreign.close();
    File idx = SD_MMC.open(index_name, FILE_READ);
    if (idx) {
      String a = idx.readStringUntil('\n'), b = idx.readStringUntil('\n'), c = idx.readStringUntil('\n'); idx.close();
      index_ok = a.startsWith(root + "/000002.JPG,") && b.startsWith(root + "/000003.JPG,") && c.startsWith(root + "/000004.JPG,");
    }
  }
  File persisted = SD_MMC.open(index_name, FILE_READ);
  bool restart_ok = false;
  if (persisted) { const String first = persisted.readStringUntil('\n'); persisted.close(); restart_ok = first.startsWith(root + "/000002.JPG,"); }
  File dir = SD_MMC.open(root);
  if (dir && dir.isDirectory()) {
    File entry;
    while ((entry = dir.openNextFile())) { String path(entry.name()); if (!path.startsWith("/")) path = root + "/" + path; entry.close();
      if (path.startsWith(root + "/") && (path.endsWith(".JPG") || path.endsWith(".TMP") || path.endsWith(".CSV") || path.endsWith(".TXT"))) SD_MMC.remove(path);
    }
    dir.close();
  }
  SD_MMC.rmdir(root);
  ok = fifo_ok && saw_oldest_removed && saw_newest && saw_protected && index_ok && restart_ok;
  result = String("{\"ok\":") + (ok ? "true" : "false") +
      ",\"artificial_limit_bytes\":" + String(FIFO_TEST_LIMIT_BYTES) +
      ",\"oldest_deleted_first\":" + String(saw_oldest_removed ? "true" : "false") +
      ",\"newest_preserved\":" + String(saw_newest ? "true" : "false") +
      ",\"protected_file_preserved\":" + String(saw_protected ? "true" : "false") +
      ",\"index_order_ok\":" + String(index_ok ? "true" : "false") +
      ",\"reopen_order_ok\":" + String(restart_ok ? "true" : "false") +
      ",\"production_archive_touched\":false,\"test_files_removed\":true}";
  xSemaphoreGive(sd_mutex);
  return ok;
}

inline String dated_path(uint32_t epoch) {
  if (epoch < 1767225600UL) return "";  // refuse unsynchronized wall clocks
  time_t t = static_cast<time_t>(epoch);
  struct tm utc{};
  gmtime_r(&t, &utc);
  char folder[32];
  char name[16];
  strftime(folder, sizeof(folder), "%Y/%m/%d", &utc);
  // Daily folders let the leaf name fit FAT 8.3: HHMMSSnn.JPG.
  strftime(name, sizeof(name), "%H%M%S", &utc);
  for (uint8_t tries = 0; tries < 100; ++tries) {
    const uint8_t sequence = static_cast<uint8_t>(++filename_sequence % 100);
    snprintf(name + 6, sizeof(name) - 6, "%02u.JPG", sequence);
    const String candidate = String(ROOT) + "/" + folder + "/" + name;
    if (!SD_MMC.exists(candidate)) return candidate;
  }
  return "";
}

inline bool save(const uint8_t *data, size_t length, uint32_t epoch) {
  if (!data || length == 0) return false;
  if (!sd_mutex) return false;
  if (!take_sd_lock(pdMS_TO_TICKS(5000))) return false;
  if (!stats.available || stats.formatting) {
    xSemaphoreGive(sd_mutex);
    return false;
  }
  const String path = dated_path(epoch);
  if (path.isEmpty()) {
    stats.error = "waiting for synchronized camera time";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  if (!make_room(static_cast<uint32_t>(length)) || !mkdirs(path)) {
    if (stats.error.isEmpty()) stats.error = "cannot create dated image folder";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  if (!valid_jpeg_bytes(data, length)) {
    stats.error = "invalid JPEG markers; image not archived";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  String tmp_path = path;
  const int extension = tmp_path.lastIndexOf('.');
  if (extension < 0) {
    stats.error = "internal archive filename has no extension";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  tmp_path = tmp_path.substring(0, extension) + ".TMP";
  SD_MMC.remove(tmp_path);
  File image = SD_MMC.open(tmp_path, FILE_WRITE);
  if (!image) {
    stats.error = "cannot create JPEG on SD card";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  const size_t written = image.write(data, length);
  image.flush();
  image.close();
  if (written != length) {
    SD_MMC.remove(tmp_path);
    stats.error = "incomplete JPEG write to SD card";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  if (!valid_jpeg_file(tmp_path, length) || !SD_MMC.rename(tmp_path, path)) {
    SD_MMC.remove(tmp_path);
    SD_MMC.remove(path);
    stats.error = "JPEG verification or atomic rename failed";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  File index = SD_MMC.open(INDEX, FILE_APPEND);
  if (!index) {
    SD_MMC.remove(path);
    stats.error = "cannot update SD archive index";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  const size_t start = index.size();
  const size_t row_written = index.printf("%s,%u\n", path.c_str(), static_cast<unsigned>(length));
  index.flush();
  tail_offset = index.size();
  index.close();
  if (row_written != path.length() + 2 + String(static_cast<unsigned>(length)).length()) {
    SD_MMC.remove(path);
    stats.error = "archive index write was incomplete";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  if (stats.count == 0) {
    head_offset = start;
    stats.oldest = path;
  }
  stats.count++;
  indexed_bytes += length;
  stats.newest = path;
  stats.last_write_epoch = epoch;
  if (!write_meta()) {
    stats.error = "image saved; archive index metadata update failed";
    refresh_space();
    xSemaphoreGive(sd_mutex);
    return true;  // Never fail capture/OCR after a JPEG has been safely written.
  }
  stats.error = "";
  refresh_space();
  xSemaphoreGive(sd_mutex);
  return true;
}

inline void scan_once_if_index_missing() {
  // Used only on first initialization or recovery from a missing index. Normal
  // captures append one row and never traverse the SD directory tree.
  std::function<void(const String &)> walk = [&](const String &directory) {
    File current = SD_MMC.open(directory);
    if (!current || !current.isDirectory()) return;
    File entry;
    while ((entry = current.openNextFile())) {
      String name(entry.name());
      String child = name.startsWith("/") ? name : directory + "/" + name;
      if (entry.isDirectory()) {
        entry.close();
        walk(child);
      } else {
        const size_t sz = entry.size();
        entry.close();
        if (safe_archive_path(child) && valid_jpeg_file(child, sz)) {
          File index = SD_MMC.open(INDEX, FILE_APPEND);
          if (index) {
            index.printf("%s,%u\n", child.c_str(), static_cast<unsigned>(sz));
            index.flush();
            tail_offset = index.size();
            index.close();
            if (!stats.count) { head_offset = 0; stats.oldest = child; }
            stats.count++;
            indexed_bytes += sz;
            stats.newest = child;
            int year, month, day, hour, minute, second, sequence;
            if (sscanf(child.c_str(), "/WATERMTR/%4d/%2d/%2d/%2d%2d%2d%2d.JPG",
                       &year, &month, &day, &hour, &minute, &second, &sequence) == 7) {
              const uint32_t stamp = utc_epoch(year, month, day, hour, minute, second);
              if (stamp > 0) stats.last_write_epoch = stamp;
            }
          }
        }
      }
    }
    current.close();
  };
  walk(ROOT);
  write_meta();
}

inline void cleanup_partial_files() {
  // One bounded-purpose traversal at boot removes only temporary FAT 8.3 files
  // left by power loss. It never runs in the capture path.
  std::function<void(const String &)> walk = [&](const String &directory) {
    File current = SD_MMC.open(directory);
    if (!current || !current.isDirectory()) return;
    File entry;
    while ((entry = current.openNextFile())) {
      String name(entry.name());
      String child = name.startsWith("/") ? name : directory + "/" + name;
      if (entry.isDirectory()) {
        entry.close();
        walk(child);
      } else {
        entry.close();
        if (name.endsWith(".TMP") && child.startsWith(String(ROOT) + "/") &&
            child.indexOf("..") < 0) SD_MMC.remove(child);
      }
    }
    current.close();
  };
  walk(ROOT);
}

inline void recover_latest_from_index() {
  stats.newest = "";
  File index = SD_MMC.open(INDEX, FILE_READ);
  if (!index) return;
  size_t offset = head_offset;
  while (stats.count && offset < tail_offset) {
    Record record;
    if (!read_record(offset, record)) break;
    if (SD_MMC.exists(record.path)) stats.newest = record.path;
    offset = record.next;
  }
  index.close();
  if (stats.newest.isEmpty()) return;
  int year, month, day, hour, minute, second, sequence;
  if (sscanf(stats.newest.c_str(), "/WATERMTR/%4d/%2d/%2d/%2d%2d%2d%2d.JPG",
             &year, &month, &day, &hour, &minute, &second, &sequence) != 7) return;
  const uint32_t stamp = utc_epoch(year, month, day, hour, minute, second);
  if (stamp > 0) stats.last_write_epoch = stamp;
}

inline void save_worker(void *opaque);

inline void initialize() {
  if (!sd_mutex) sd_mutex = xSemaphoreCreateMutex();
  if (!sd_mutex) {
    stats.error = "cannot create SD card lock";
    return;
  }
  xSemaphoreTake(sd_mutex, portMAX_DELAY);
  // 1-bit leaves GPIO4/D1 free for the flash LED. Use the default SDMMC clock
  // rather than high-speed mode to reduce signal-integrity sensitivity on the
  // short ESP32-CAM board traces. Never format after a mount failure.
  if (!SD_MMC.begin("/sdcard", true, false, SDMMC_FREQ_DEFAULT)) {
    stats.available = false;
    stats.error = "SD_MMC 1-bit mount failed; card not formatted";
    xSemaphoreGive(sd_mutex);
    return;
  }
  stats.card_type = static_cast<uint8_t>(SD_MMC.cardType());
  stats.capacity = SD_MMC.totalBytes();
  stats.used = SD_MMC.usedBytes();
  stats.free = stats.capacity > stats.used ? stats.capacity - stats.used : 0;
  stats.available = true;
  stats.mounted = true;
  stats.archive_root_exists = SD_MMC.exists(ROOT);
  if (!stats.archive_root_exists && !SD_MMC.mkdir(ROOT)) {
    stats.available = false;
    stats.error = "cannot create FAT 8.3 archive root /WATERMTR";
    xSemaphoreGive(sd_mutex);
    return;
  }
  stats.archive_root_exists = true;
  if (!SD_MMC.exists(INDEX)) {
    File f = SD_MMC.open(INDEX, FILE_WRITE);
    if (f) f.close();
  }
  cleanup_partial_files();
  if (!read_meta()) {
    head_offset = tail_offset = 0;
    stats.count = 0;
    indexed_bytes = 0;
    scan_once_if_index_missing();
  }
  // Recover a power loss between deleting a JPEG and advancing the FIFO head.
  Record first;
  while (stats.count && read_record(head_offset, first) && !SD_MMC.exists(first.path)) {
    head_offset = first.next;
    stats.count--;
    indexed_bytes = indexed_bytes >= first.size ? indexed_bytes - first.size : 0;
  }
  if (stats.count && read_record(head_offset, first)) stats.oldest = first.path;
  recover_latest_from_index();
  write_meta();
  if (stats.newest.isEmpty() && stats.count) {
    File idx = SD_MMC.open(INDEX, FILE_READ);
    size_t off = head_offset;
    while (idx && off < tail_offset) {
      Record r;
      if (!read_record(off, r)) break;
      if (SD_MMC.exists(r.path)) stats.newest = r.path;
      off = r.next;
    }
    if (idx) idx.close();
  }
  stats.error = "";
  refresh_space();
  xSemaphoreGive(sd_mutex);

  // Serialize FAT operations through one writer. This bounded queue preserves
  // captures when an extra retry arrives while an earlier SD write is active.
  if (!save_queue) save_queue = xQueueCreate(SAVE_QUEUE_DEPTH, sizeof(SaveJob *));
  if (!save_queue) {
    stats.error = "SD save queue creation failed";
    return;
  }
  if (xTaskCreatePinnedToCore(save_worker, "wm_sd_writer", 6144, nullptr, 1, nullptr, 0) != pdPASS) {
    stats.error = "SD writer task could not start";
    save_queue = nullptr;
  }
}

// SD_MMC.begin() and recovery of a damaged/slow FAT index can block for several
// seconds. Never run that work in ESPHome's setup()/loop task: camera, Wi-Fi,
// HTTP and API must remain available when the card is slow or faulty.
inline void initialize_worker(void *opaque) {
  (void)opaque;
  initialize();
  sd_init_task = nullptr;
  vTaskDelete(nullptr);
}

inline bool schedule_initialize() {
  if (sd_init_task) return true;
  const BaseType_t created = xTaskCreatePinnedToCore(
      initialize_worker, "wm_sd_init", 8192, nullptr, 0, &sd_init_task, 0);
  if (created != pdPASS) {
    sd_init_task = nullptr;
    stats.error = "Kunne ikke starte SD-initialisering; kamera og netværk fortsætter uden arkiv";
    return false;
  }
  return true;
}

inline bool save_in_progress_internal() {
  bool pending;
  portENTER_CRITICAL(&save_state_mux);
  pending = queued_saves > 0 || save_worker_busy;
  portEXIT_CRITICAL(&save_state_mux);
  return pending;
}

inline void save_worker(void *opaque) {
  (void)opaque;
  for (;;) {
    SaveJob *job = nullptr;
    if (xQueueReceive(save_queue, &job, portMAX_DELAY) != pdTRUE || !job) continue;
    portENTER_CRITICAL(&save_state_mux);
    if (queued_saves) queued_saves--;
    save_worker_busy = true;
    portEXIT_CRITICAL(&save_state_mux);

    // Keep GPIO4 off during SDMMC activity (one-bit mode leaves it unused).
    for (uint8_t wait = 0; led_is_active && wait < 30; ++wait) vTaskDelay(pdMS_TO_TICKS(50));
    const bool ok = save(job->data, job->length, job->epoch);
    if (!ok) {
      portENTER_CRITICAL(&save_state_mux);
      save_failures++;
      portEXIT_CRITICAL(&save_state_mux);
      if (stats.error.isEmpty()) stats.error = "SD save failed; image analysis continues from RAM";
    }
    heap_caps_free(job->data);
    delete job;
    portENTER_CRITICAL(&save_state_mux);
    save_worker_busy = false;
    portEXIT_CRITICAL(&save_state_mux);
  }
}

inline bool queue_save(const uint8_t *data, size_t length, uint32_t epoch) {
  if (!data || length < 4 || length > MAX_QUEUED_JPEG_BYTES || !valid_jpeg_bytes(data, length)) {
    stats.error = "Invalid or incomplete JPEG; image was not archived";
    return false;
  }
  if (!stats.available || stats.formatting || !save_queue) {
    if (!save_queue) stats.error = "SD writer queue is unavailable";
    return false;
  }
  uint8_t *copy = static_cast<uint8_t *>(heap_caps_malloc(length, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  SaveJob *job = copy ? new (std::nothrow) SaveJob{copy, length, epoch} : nullptr;
  if (!copy || !job) {
    if (copy) heap_caps_free(copy);
    delete job;
    portENTER_CRITICAL(&save_state_mux);
    save_queue_drops++;
    portEXIT_CRITICAL(&save_state_mux);
    stats.error = "Not enough PSRAM to queue image for SD archive";
    return false;
  }
  memcpy(copy, data, length);
  portENTER_CRITICAL(&save_state_mux);
  queued_saves++;
  portEXIT_CRITICAL(&save_state_mux);
  if (xQueueSend(save_queue, &job, 0) != pdTRUE) {
    portENTER_CRITICAL(&save_state_mux);
    if (queued_saves) queued_saves--;
    save_queue_drops++;
    portEXIT_CRITICAL(&save_state_mux);
    heap_caps_free(copy);
    delete job;
    stats.error = "SD writer queue is full; image was not archived";
    return false;
  }
  return true;
}

inline bool format_card() {
  if (!take_sd_lock(pdMS_TO_TICKS(1000))) {
    stats.error = "SD-kortet er optaget; formatering blev afvist";
    return false;
  }
  if (save_in_progress_internal() || !stats.mounted || SD_MMC._card == nullptr) {
    stats.error = "SD-kortet er ikke monteret; formatering blev afvist";
    xSemaphoreGive(sd_mutex);
    return false;
  }
  stats.formatting = true;
  stats.error = "Formaterer SD-kort efter eksplicit bekræftelse";
  const esp_err_t result = esp_vfs_fat_sdcard_format("/sdcard", SD_MMC._card);
  if (result != ESP_OK) {
    stats.formatting = false;
    stats.available = stats.mounted = false;
    stats.error = String("Formatering fejlede: ") + esp_err_to_name(result);
    xSemaphoreGive(sd_mutex);
    return false;
  }
  stats.count = 0;
  stats.capacity = stats.used = stats.free = indexed_bytes = 0;
  stats.oldest = stats.newest = "";
  stats.last_write_epoch = 0;
  stats.overwrite_count = 0;
  head_offset = tail_offset = 0;
  stats.available = stats.mounted = false;
  bool ok = SD_MMC.exists(ROOT) || SD_MMC.mkdir(ROOT);
  File index = ok ? SD_MMC.open(INDEX, FILE_WRITE) : File();
  ok = ok && static_cast<bool>(index);
  if (index) index.close();
  const String check_path = String(ROOT) + "/CHK00001.TMP";
  File check = ok ? SD_MMC.open(check_path, FILE_WRITE) : File();
  const uint8_t marker[4] = {'W','M','2','0'};
  ok = ok && static_cast<bool>(check) && check.write(marker, sizeof(marker)) == sizeof(marker);
  if (check) check.close();
  File verify = ok ? SD_MMC.open(check_path, FILE_READ) : File();
  uint8_t readback[4]{};
  ok = ok && static_cast<bool>(verify) && verify.read(readback, sizeof(readback)) == sizeof(readback) &&
       memcmp(marker, readback, sizeof(marker)) == 0;
  if (verify) verify.close();
  SD_MMC.remove(check_path);
  if (ok) {
    stats.available = stats.mounted = true;
    stats.archive_root_exists = true;
    stats.card_type = static_cast<uint8_t>(SD_MMC.cardType());
    stats.formatting = false;
    stats.error = "";
    write_meta();
    refresh_space();
  } else {
    stats.available = stats.mounted = false;
    stats.formatting = false;
    stats.error = "Kortet blev formateret, men arkivets læse-/skrivetest fejlede";
  }
  xSemaphoreGive(sd_mutex);
  return ok;
}

inline String json_escape(const String &input) {
  String out;
  for (size_t i = 0; i < input.length(); ++i) {
    char c = input[i];
    if (c == '\\' || c == '"') out += '\\';
    if (c >= 32) out += c;
  }
  return out;
}

inline esp_err_t status_handler(httpd_req_t *req) {
  if (!take_sd_lock()) {
    httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "SD card busy");
    return ESP_OK;
  }
  if (stats.available) refresh_space();
  String out = "{\"available\":" + String(stats.available ? "true" : "false") +
    ",\"firmware_version\":\"" + String(FIRMWARE_VERSION) + "\"" +
    ",\"capacity_bytes\":" + String(static_cast<unsigned long long>(stats.capacity)) +
    ",\"used_bytes\":" + String(static_cast<unsigned long long>(stats.used)) +
    ",\"free_bytes\":" + String(static_cast<unsigned long long>(stats.free)) +
    ",\"image_count\":" + String(stats.count) +
    ",\"indexed_jpeg_bytes\":" + String(static_cast<unsigned long long>(indexed_bytes)) +
    ",\"average_jpeg_bytes\":" + String(stats.count ? static_cast<unsigned long long>(indexed_bytes / stats.count) : 0) +
    ",\"allocation_unit_bytes\":null" +
    ",\"oldest_image\":\"" + json_escape(stats.oldest) +
    "\",\"newest_image\":\"" + json_escape(stats.newest) +
    "\",\"last_write_epoch\":" + String(stats.last_write_epoch) +
    ",\"mounted\":" + String(stats.mounted ? "true" : "false") +
    ",\"formatting\":" + String(stats.formatting ? "true" : "false") +
    ",\"formatted\":" + String(stats.mounted ? "true" : "false") +
    ",\"overwrite_active\":" + String(stats.overwrite_active ? "true" : "false") +
    ",\"overwrite_count\":" + String(stats.overwrite_count) +
    ",\"save_pending\":" + String(save_in_progress_internal() ? "true" : "false") +
    ",\"save_queue_depth\":" + String(static_cast<uint32_t>(save_queue ? uxQueueMessagesWaiting(save_queue) : 0)) +
    ",\"save_failures\":" + String(save_failures) +
    ",\"save_queue_drops\":" + String(save_queue_drops) +
    ",\"card_type\":" + String(static_cast<int>(stats.card_type)) +
    ",\"archive_root_exists\":" + String(stats.archive_root_exists ? "true" : "false") +
    ",\"error\":\"" + json_escape(stats.error) +
    "\",\"led_percent\":" + String(static_cast<int>(led_level * 100)) +
    ",\"exposure_compensation\":" + String(exposure_compensation) +
    ",\"gain_ceiling\":" + String(gain_ceiling) + "}";
  xSemaphoreGive(sd_mutex);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  return httpd_resp_send(req, out.c_str(), out.length());
}

inline esp_err_t diagnostics_handler(httpd_req_t *req) {
  char query[80]{}, offset_text[24]{};
  size_t offset = head_offset;
  uint32_t limit = 50;
  if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK) {
    if (httpd_query_key_value(query, "offset", offset_text, sizeof(offset_text)) == ESP_OK) {
      char *end = nullptr; const unsigned long parsed = strtoul(offset_text, &end, 10);
      if (!end || *end) { httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "invalid index offset"); return ESP_OK; }
      offset = static_cast<size_t>(parsed);
    }
    if (httpd_query_key_value(query, "limit", offset_text, sizeof(offset_text)) == ESP_OK) {
      char *end = nullptr; const unsigned long parsed = strtoul(offset_text, &end, 10);
      if (!end || *end || parsed == 0 || parsed > 100) { httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "limit must be 1..100"); return ESP_OK; }
      limit = static_cast<uint32_t>(parsed);
    }
  }
  if (!take_sd_lock()) { httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "SD card busy"); return ESP_OK; }
  if (stats.available) refresh_space();
  File index = stats.available ? SD_MMC.open(INDEX, FILE_READ) : File();
  size_t next = offset;
  uint32_t returned = 0;
  String items = "[";
  while (index && next < tail_offset && returned < limit) {
    Record record;
    if (!read_record(next, record) || record.next <= next) break;
    if (returned) items += ",";
    const bool present = SD_MMC.exists(record.path);
    items += "{\"path\":\""; items += json_escape(record.path); items += "\",\"bytes\":";
    items += String(record.size); items += ",\"exists\":"; items += present ? "true" : "false"; items += "}";
    next = record.next; returned++;
  }
  if (index) index.close();
  items += "]";
  const uint32_t average = stats.count ? static_cast<uint32_t>(indexed_bytes / stats.count) : 0;
  String out = "{\"mounted\":" + String(stats.mounted ? "true" : "false") +
      ",\"capacity_bytes\":" + String(static_cast<unsigned long long>(stats.capacity)) +
      ",\"used_bytes\":" + String(static_cast<unsigned long long>(stats.used)) +
      ",\"free_bytes\":" + String(static_cast<unsigned long long>(stats.free)) +
      ",\"image_count\":" + String(stats.count) +
      ",\"indexed_jpeg_bytes\":" + String(static_cast<unsigned long long>(indexed_bytes)) +
      ",\"average_jpeg_bytes\":" + String(average) +
      ",\"allocation_unit_bytes\":null,\"allocation_unit_source\":\"not exposed by current ESPHome SD_MMC wrapper\""
      ",\"unindexed_file_scan\":false,\"temporary_file_scan\":false"
      ",\"index_offset\":" + String(static_cast<unsigned long long>(offset)) +
      ",\"next_index_offset\":" + String(static_cast<unsigned long long>(next)) +
      ",\"returned\":" + String(returned) + ",\"index_entries\":" + items + "}";
  xSemaphoreGive(sd_mutex);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  return httpd_resp_send(req, out.c_str(), out.length());
}

inline esp_err_t images_handler(httpd_req_t *req) {
  char query[96]{};
  char selected_date[11]{};
  char page_text[12]{};
  bool filtered = false;
  uint32_t page_offset = 0;
  if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK) {
    if (httpd_query_key_value(query, "date", selected_date, sizeof(selected_date)) == ESP_OK) {
      if (strlen(selected_date) != 10 || selected_date[4] != '-' || selected_date[7] != '-') {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "date must be YYYY-MM-DD");
        return ESP_OK;
      }
      for (uint8_t i = 0; i < 10; ++i)
        if (i != 4 && i != 7 && (selected_date[i] < '0' || selected_date[i] > '9')) {
          httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "date must be YYYY-MM-DD");
          return ESP_OK;
        }
      filtered = true;
    }
    if (httpd_query_key_value(query, "offset", page_text, sizeof(page_text)) == ESP_OK)
      page_offset = static_cast<uint32_t>(strtoul(page_text, nullptr, 10));
  }
  struct Item { String path; uint32_t size; };
  Item latest[MAX_GALLERY_ITEMS];
  uint32_t total = 0;
  if (!take_sd_lock()) {
    httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "SD card busy");
    return ESP_OK;
  }
  const bool available = stats.available;
  uint32_t count = stats.count;
  size_t offset = head_offset;
  const size_t stop = tail_offset;
  File index = available ? SD_MMC.open(INDEX, FILE_READ) : File();
  uint32_t matched = 0;
  if (filtered && index) {
    const String folder = String(ROOT) + "/" + String(selected_date).substring(0, 4) + "/" +
      String(selected_date).substring(5, 7) + "/" + String(selected_date).substring(8, 10) + "/";
    index.seek(offset);
    uint32_t rows = 0;
    while (index.position() < stop && rows < count) {
      String line = index.readStringUntil('\n');
      rows++;
      const int comma = line.lastIndexOf(',');
      if (comma <= 0) continue;
      String path = line.substring(0, comma);
      uint32_t size = static_cast<uint32_t>(line.substring(comma + 1).toInt());
      // INDEX is maintained transactionally by image writes and FIFO. Do not
      // open every JPEG just to test existence while scanning a date: that
      // turns each archive page request into hundreds of slow FAT lookups.
      // The image endpoint verifies the selected file when it is actually read.
      if (path.startsWith(folder) && size) {
        if (matched >= page_offset && total < MAX_GALLERY_ITEMS)
          latest[total++] = {path, size};
        matched++;
      }
    }
  } else if (index) {
    size_t end = stop;
    while (end > offset && total < MAX_GALLERY_ITEMS) {
      // The unfiltered view returns only the newest 100 rows; dated browsing
      // scans the index only on demand and is paginated by the UI.
      size_t p = end;
      if (p > offset) {
        index.seek(p - 1);
        if (index.read() == '\n') p--;
      }
      bool found_separator = false;
      size_t row_start = offset;
      while (p > offset) {
        --p;
        index.seek(p);
        if (index.read() == '\n') {
          row_start = p + 1;
          found_separator = true;
          break;
        }
      }
      index.seek(row_start);
      String line = index.readStringUntil('\n');
      const int comma = line.lastIndexOf(',');
      if (comma > 0) {
        String path = line.substring(0, comma);
        uint32_t size = static_cast<uint32_t>(line.substring(comma + 1).toInt());
        if (path.startsWith(String(ROOT) + "/") && size && SD_MMC.exists(path)) {
          latest[total % MAX_GALLERY_ITEMS] = {path, size};
          total++;
        }
      }
      if (!found_separator || row_start <= offset) break;
      end = row_start;
    }
    matched = count;
  }
  const uint32_t n = filtered ? total : min(total, MAX_GALLERY_ITEMS);
  const bool truncated = filtered ? page_offset + n < matched : count > n;
  index.close();
  String out = "{\"available\":" + String(available ? "true" : "false") +
    ",\"image_count\":" + String(count) + ",\"match_count\":" + String(matched) +
    ",\"offset\":" + String(page_offset) + ",\"truncated\":" +
    String(truncated ? "true" : "false") + ",\"images\":[";
  for (uint32_t i = 0; i < n; ++i) {
    const uint32_t at = filtered ? i : total - 1 - i;
    const Item &item = latest[at % MAX_GALLERY_ITEMS];
    if (i) out += ',';
    out += "{\"path\":\"" + json_escape(item.path) + "\",\"size\":" + String(item.size) + "}";
  }
  out += "]}";
  xSemaphoreGive(sd_mutex);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  return httpd_resp_send(req, out.c_str(), out.length());
}

inline esp_err_t image_handler(httpd_req_t *req) {
  char query[384]{};
  char path[300]{};
  if (httpd_req_get_url_query_str(req, query, sizeof(query)) != ESP_OK ||
      httpd_query_key_value(query, "path", path, sizeof(path)) != ESP_OK) {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "missing path");
    return ESP_OK;
  }
  String safe(path);
  if (!safe_archive_path(safe)) {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "invalid path");
    return ESP_OK;
  }
  if (!take_sd_lock()) {
    httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "SD card busy");
    return ESP_OK;
  }
  File file = SD_MMC.open(safe, FILE_READ);
  if (!file) {
    xSemaphoreGive(sd_mutex);
    httpd_resp_send_err(req, HTTPD_404_NOT_FOUND, "image not found");
    return ESP_OK;
  }
  httpd_resp_set_type(req, "image/jpeg");
  uint8_t buffer[2048];
  while (file.available()) {
    const size_t n = file.read(buffer, sizeof(buffer));
    if (!n || httpd_resp_send_chunk(req, reinterpret_cast<const char *>(buffer), n) != ESP_OK) break;
  }
  file.close();
  xSemaphoreGive(sd_mutex);
  httpd_resp_send_chunk(req, nullptr, 0);
  return ESP_OK;
}

inline esp_err_t gallery_handler(httpd_req_t *req) {
  static const char html[] PROGMEM =
    "<!doctype html><meta name=viewport content='width=device-width'><title>Water meter archive</title>"
    "<style>body{font:16px system-ui;background:#101820;color:#eee;margin:1rem}img{width:100%;max-width:720px}"
    ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:1rem}article{background:#1d2935;padding:1rem;border-radius:10px}</style>"
    "<h1>Water meter images</h1><p id=s></p><div id=g class=grid></div><script>async function load(){"
    "let d=await(await fetch('/api/images')).json();document.getElementById('s').textContent=d.available?"
    "d.image_count+' stored images':'SD card unavailable';document.getElementById('g').innerHTML=d.images.map(x=>"
    "'<article><img loading=lazy src=\"/image?path='+encodeURI(x.path)+'\"><p>'+x.path.split('/').slice(-3).join('/')+'</p></article>').join('')}load()</script>";
  httpd_resp_set_type(req, "text/html; charset=utf-8");
  return httpd_resp_send(req, html, HTTPD_RESP_USE_STRLEN);
}

inline esp_err_t settings_handler(httpd_req_t *req) {
  char query[96]{};
  if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK) {
    char value[24]{};
    if (httpd_query_key_value(query, "led", value, sizeof(value)) == ESP_OK)
      led_level = constrain(atoi(value), 0, 100) / 100.0f;
    if (httpd_query_key_value(query, "ae", value, sizeof(value)) == ESP_OK) {
      exposure_compensation = constrain(atoi(value), -2, 2);
      sensor_t *sensor = esp_camera_sensor_get();
      if (sensor && sensor->set_ae_level) sensor->set_ae_level(sensor, exposure_compensation);
    }
    if (httpd_query_key_value(query, "gain", value, sizeof(value)) == ESP_OK) {
      gain_ceiling = constrain(atoi(value), 0, 6);
      sensor_t *sensor = esp_camera_sensor_get();
      if (sensor && sensor->set_gainceiling) sensor->set_gainceiling(sensor, static_cast<gainceiling_t>(gain_ceiling));
    }
  }
  httpd_resp_set_type(req, "application/json");
  return httpd_resp_send(req, "{\"ok\":true}", HTTPD_RESP_USE_STRLEN);
}

inline esp_err_t format_handler(httpd_req_t *req) {
  char body[64]{};
  if (req->content_len <= 0 || req->content_len >= sizeof(body)) {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "confirmation text required");
    return ESP_OK;
  }
  const int received = httpd_req_recv(req, body, req->content_len);
  if (received != req->content_len || String(body) != "FORMATÉR SD-KORT") {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "explicit confirmation phrase does not match");
    return ESP_OK;
  }
  if (!stats.mounted) {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "SD card is not mounted");
    return ESP_OK;
  }
  const bool ok = format_card();
  const String out = String("{\"ok\":") + (ok ? "true" : "false") +
      ",\"mounted\":" + String(stats.mounted ? "true" : "false") +
      ",\"image_count\":" + String(stats.count) +
      ",\"capacity_bytes\":" + String(static_cast<unsigned long long>(stats.capacity)) +
      ",\"error\":\"" + json_escape(stats.error) + "\"}";
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  return httpd_resp_send(req, out.c_str(), out.length());
}

inline esp_err_t fifo_test_handler(httpd_req_t *req) {
  char body[40]{};
  if (req->content_len <= 0 || req->content_len >= sizeof(body)) {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "explicit FIFO test confirmation required");
    return ESP_OK;
  }
  const int received = httpd_req_recv(req, body, req->content_len);
  if (received != req->content_len || String(body) != "RUN FIFO SELF TEST") {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "confirmation phrase does not match");
    return ESP_OK;
  }
  String result;
  const bool ok = run_fifo_self_test(result);
  if (result.isEmpty()) result = "{\"ok\":false,\"error\":\"SD card unavailable or lock timeout\",\"production_archive_touched\":false}";
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  return httpd_resp_send(req, result.c_str(), result.length());
}

inline void start_gallery_server() {
  if (gallery_server) return;
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = 8081;
  config.ctrl_port = 32769;
  config.stack_size = 6144;
  config.max_uri_handlers = 10;
  if (httpd_start(&gallery_server, &config) != ESP_OK) {
    stats.error = "SD gallery HTTP server failed to start";
    gallery_server = nullptr;
    return;
  }
  httpd_uri_t root{.uri="/", .method=HTTP_GET, .handler=gallery_handler, .user_ctx=nullptr};
  httpd_uri_t status{.uri="/api/status", .method=HTTP_GET, .handler=status_handler, .user_ctx=nullptr};
  httpd_uri_t diagnostics{.uri="/api/diagnostics", .method=HTTP_GET, .handler=diagnostics_handler, .user_ctx=nullptr};
  httpd_uri_t images{.uri="/api/images", .method=HTTP_GET, .handler=images_handler, .user_ctx=nullptr};
  httpd_uri_t image{.uri="/image", .method=HTTP_GET, .handler=image_handler, .user_ctx=nullptr};
  httpd_uri_t settings{.uri="/settings", .method=HTTP_GET, .handler=settings_handler, .user_ctx=nullptr};
  httpd_uri_t format{.uri="/admin/format", .method=HTTP_POST, .handler=format_handler, .user_ctx=nullptr};
  httpd_uri_t fifo_test{.uri="/admin/fifo-test", .method=HTTP_POST, .handler=fifo_test_handler, .user_ctx=nullptr};
  httpd_register_uri_handler(gallery_server, &root);
  httpd_register_uri_handler(gallery_server, &status);
  httpd_register_uri_handler(gallery_server, &diagnostics);
  httpd_register_uri_handler(gallery_server, &images);
  httpd_register_uri_handler(gallery_server, &image);
  httpd_register_uri_handler(gallery_server, &settings);
  httpd_register_uri_handler(gallery_server, &format);
  httpd_register_uri_handler(gallery_server, &fifo_test);
}

inline void set_led_level(float level) { led_level = constrain(level, 0.0f, 1.0f); }
inline void set_camera_quality(int ae, int gain) {
  exposure_compensation = constrain(ae, -2, 2);
  gain_ceiling = constrain(gain, 0, 6);
  sensor_t *sensor = esp_camera_sensor_get();
  if (!sensor) return;
  if (sensor->set_ae_level) sensor->set_ae_level(sensor, exposure_compensation);
  if (sensor->set_gainceiling) sensor->set_gainceiling(sensor, static_cast<gainceiling_t>(gain_ceiling));
}

inline bool available() { return stats.available; }
inline uint64_t capacity() { return stats.capacity; }
inline uint64_t used() { return stats.used; }
inline uint64_t free() { return stats.free; }
inline uint32_t count() { return stats.count; }
inline String oldest() { return stats.oldest; }
inline String newest() { return stats.newest; }
inline String error() { return stats.error; }
inline bool mounted() { return stats.mounted; }
inline bool formatting() { return stats.formatting; }
inline bool overwrite_active() { return stats.overwrite_active; }
inline uint32_t overwrite_count() { return stats.overwrite_count; }
inline uint32_t last_write_epoch() { return stats.last_write_epoch; }
inline uint64_t card_capacity() { return stats.capacity; }
inline bool save_in_progress() { return save_in_progress_internal(); }
inline float flash_level() { return led_level; }
inline void capture_start() { led_is_active = true; }
inline void capture_end() { led_is_active = false; }
inline bool led_active() { return led_is_active; }
inline int ae_level() { return exposure_compensation; }
inline int gain_level() { return gain_ceiling; }

}  // namespace water_meter_sd
