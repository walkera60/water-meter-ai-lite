from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class FirmwareStartupTests(unittest.TestCase):
    def test_sd_mount_is_scheduled_outside_esphome_setup_loop(self):
        yaml = (ROOT / "esphome" / "water-meter-cam.yaml").read_text(encoding="utf-8")
        header = (ROOT / "esphome" / "water_meter_sd.h").read_text(encoding="utf-8")
        self.assertIn("water_meter_sd::schedule_initialize();", yaml)
        self.assertNotIn("water_meter_sd::initialize();", yaml)
        self.assertIn('xTaskCreatePinnedToCore(\n      initialize_worker, "wm_sd_init", 8192, nullptr, 0, &sd_init_task, 0)', header)

    def test_fifo_self_test_is_not_invoked_during_startup(self):
        yaml = (ROOT / "esphome" / "water-meter-cam.yaml").read_text(encoding="utf-8")
        boot = yaml.split("  on_boot:", 1)[1].split("\nesp32:", 1)[0]
        self.assertNotIn("run_fifo_self_test", boot)
        self.assertNotIn("diagnostics_handler", boot)
        self.assertNotIn("format_card", boot)

    def test_date_filtered_archive_scan_uses_the_index_without_per_row_fat_lookups(self):
        header = (ROOT / "esphome" / "water_meter_sd.h").read_text(encoding="utf-8")
        filtered = header.split("if (filtered && index)", 1)[1].split("} else if (index)", 1)[0]
        self.assertIn("path.startsWith(folder) && size", filtered)
        self.assertNotIn("SD_MMC.exists(path)", filtered)
        self.assertIn("image_handler", header)


if __name__ == "__main__":
    unittest.main()
