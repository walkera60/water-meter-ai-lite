import json,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from water_meter_ai_lite import runtime
from water_meter_ai_lite.runtime import MeterService

class AutomaticRecording21(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.old_data=runtime.DATA; self.old_options=runtime.OPTIONS_PATH
        runtime.DATA=Path(self.tmp.name); runtime.OPTIONS_PATH=runtime.DATA/'options.json'
        runtime.OPTIONS_PATH.write_text(json.dumps({'interval':300,'water_price_per_m3':16.71,'wastewater_fee_per_m3':77.29}))
        self.service=MeterService(start_worker=False)
        self.service.db.execute('INSERT INTO readings VALUES(?,?,?,?)',(time.time()-600,48.746,0.95,0.094)); self.service.db.commit()
        self.service.history_available=True
        self.service.status['last_valid']={'timestamp':time.time()-600,'value_m3':48.746}
    def tearDown(self):
        self.service.db.close(); runtime.DATA=self.old_data; runtime.OPTIONS_PATH=self.old_options; self.tmp.cleanup()
    def sample(self,value,quality=True):
        digits=f'{value//1000:05d}.{value%1000:03d}'
        return {'status':'ready','image_id':'a'*32,'lcd_digits':digits,'lcd_found':True,
            'sequence_localization':{'quality_passes':2},'orientation_diagnostics':{'sequence_angle':0},
            'adaptive_recapture':{'attempted':False},'sharpness':10,'brightness':80,'clipped_ratio':0,
            'ai_diagnostics':{'sequence_ocr':{'large':{'text':digits[:5]},'small':{'text':digits[-3:]},
                'candidate':digits,'shape_ok':quality,'uncertain':False,'confidence':0.97,'inference_ms':700}}}
    def test_switch_persists_across_runtime_restart_without_touching_meter_history(self):
        before=self.service.db.execute('SELECT COUNT(*),SUM(cost) FROM readings').fetchone()
        result,code=self.service.set_recording_enabled({'enabled':True})
        self.assertEqual(code,200); self.assertTrue(result['automatic_recording'])
        saved=json.loads((runtime.DATA/'production-state.json').read_text())
        self.assertTrue(saved['automatic_recording'])
        self.service.db.close(); second=MeterService(start_worker=False)
        self.assertTrue(second.production_state['automatic_recording'])
        self.assertEqual(before,second.db.execute('SELECT COUNT(*),SUM(cost) FROM readings').fetchone())
        second.db.close(); self.service.db=runtime.sqlite3.connect(runtime.DATA/'readings.db')
    def test_off_keeps_capture_and_ocr_but_does_not_commit(self):
        sample=self.sample(48748)
        with patch.object(self.service,'capture_sample',return_value=({'sample':sample},200)):
            data,code=self.service.capture()
        self.assertEqual(code,200); self.assertEqual(data['reading']['value_liters'],48748)
        self.assertEqual(self.service.db.execute('SELECT COUNT(*) FROM readings').fetchone()[0],1)
        self.assertFalse(data['automatic_recording'])
    def test_on_commits_only_valid_increasing_reading_with_locked_tariff(self):
        self.service.set_recording_enabled({'enabled':True})
        sample=self.sample(48751)
        self.service.camera_quality={'sharpness':10,'brightness':80,'clipped_ratio':0}
        with patch.object(self.service,'capture_sample',return_value=({'sample':sample},200)):
            self.service.capture()
        row=self.service.db.execute('SELECT value_m3,cost FROM readings ORDER BY ts DESC LIMIT 1').fetchone()
        self.assertAlmostEqual(row[0],48.751); self.assertAlmostEqual(row[1],0.47)

    @staticmethod
    def frame(value,timestamp,confidence=.97,**changes):
        frame={'timestamp':timestamp,'candidate_liters':value,'confidence':confidence,
            'shape_ok':True,'uncertain':False,'recapture_recommended':False,'lcd_found':True,
            'localization_quality_passes':2,'orientation_ok':True,'sharpness':7.0,
            'brightness':85.0,'clipped_ratio':0.0}
        frame.update(changes)
        return frame

    def test_recapture_accepts_plausible_monotone_liter_steps_and_uses_latest_timestamp(self):
        self.service.set_recording_enabled({'enabled':True})
        now=time.time(); baseline=now-300
        self.service.status['last_valid']={'timestamp':baseline,'value_m3':49.208}
        self.service.camera_quality={'sharpness':7,'brightness':85,'clipped_ratio':0}
        first=self.frame(49209,now-3,.88)
        second=self.frame(49210,now,.97)
        # The former gate rejected this valid pair because its strings differ.
        self.assertNotEqual(first['candidate_liters'],second['candidate_liters'])
        self.assertTrue(second['candidate_liters']>=first['candidate_liters'])
        self.assertTrue(self.service._recapture_sequence_is_credible(first,second))
        sample=self.sample(49210)
        sample.update({'captured_at_epoch':now,'last_success':now,
            'adaptive_recapture':{'attempted':True,'candidates_agree':False,'credible_sequence':True,
                'first_candidate':'00049209','second_candidate':'00049210','selected':2}})
        sample['ai_diagnostics']['sequence_ocr']['confidence']=.97
        with patch.object(self.service,'capture_sample',return_value=({'sample':sample},200)):
            data,code=self.service.capture()
        self.assertEqual(code,200)
        self.assertEqual(data['reading']['recording'],'active')
        self.assertEqual(data['reading']['value_liters'],49210)
        stored=self.service.db.execute('SELECT ts,value_m3 FROM readings ORDER BY ts DESC LIMIT 1').fetchone()
        self.assertAlmostEqual(stored[0],now,places=3)
        self.assertAlmostEqual(stored[1],49.210)

    def test_recapture_rejects_decrease_unrealistic_flow_low_confidence_and_poor_image(self):
        now=time.time(); self.service.status['last_valid']={'timestamp':now-300,'value_m3':49.208}
        first=self.frame(49209,now-3,.95)
        self.assertFalse(self.service._recapture_sequence_is_credible(first,self.frame(49208,now,.99)))
        self.assertFalse(self.service._recapture_sequence_is_credible(first,self.frame(49220,now,.99)))
        self.assertFalse(self.service._recapture_sequence_is_credible(first,self.frame(49210,now,.89)))
        self.assertFalse(self.service._recapture_sequence_is_credible(first,self.frame(49210,now,.99,sharpness=1.0)))
        self.assertFalse(self.service._recapture_sequence_is_credible(first,self.frame(49210,now,.99,orientation_ok=False)))

    def test_recapture_rejection_preserves_old_reading_when_sequence_not_credible(self):
        self.service.set_recording_enabled({'enabled':True})
        sample=self.sample(48750)
        sample['adaptive_recapture']={'attempted':True,'candidates_agree':False,'credible_sequence':False,
            'first_candidate':'00048749','second_candidate':'00048750'}
        before=self.service.db.execute('SELECT COUNT(*),SUM(cost) FROM readings').fetchone()
        with patch.object(self.service,'capture_sample',return_value=({'sample':sample},200)):
            data,code=self.service.capture()
        after=self.service.db.execute('SELECT COUNT(*),SUM(cost) FROM readings').fetchone()
        self.assertEqual(code,200)
        self.assertEqual(data['reading']['error'],'Repeated captures disagreed')
        self.assertEqual(before,after)
    def test_bad_values_are_rejected_without_disabling_switch(self):
        self.service.set_recording_enabled({'enabled':True})
        before=self.service.db.execute('SELECT COUNT(*),SUM(cost) FROM readings').fetchone()
        for value in (48745,48746,49999):
            with patch.object(self.service,'capture_sample',return_value=({'sample':self.sample(value)},200)):
                self.service.capture()
            self.assertTrue(self.service.production_state['automatic_recording'])
        self.assertEqual(before,self.service.db.execute('SELECT COUNT(*),SUM(cost) FROM readings').fetchone())
        self.assertEqual(self.service.status['last_valid']['value_m3'],48.746)

    def test_outage_gap_is_distributed_as_estimated_without_changing_documented_totals(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        tz=ZoneInfo('Europe/Copenhagen')
        start=datetime(2024,12,16,16,25,tzinfo=tz).timestamp()
        end=datetime(2024,12,16,22,9,tzinfo=tz).timestamp()
        self.service.db.execute('DELETE FROM readings')
        self.service.db.executemany('INSERT INTO readings VALUES(?,?,?,?)',[
            (start,48.746,.95,.094),(end,48.861,.98,10.81)])
        self.service.db.commit()
        self.service.production_state['events']=[{
            'type':'estimated_outage_interval','from_timestamp':start,'to_timestamp':end,
            'documented_delta_liters':115,'documented_cost_dkk':10.81,
            'time_distribution':'estimated; endpoint readings only'}]
        now=datetime(2024,12,16,22,10,tzinfo=tz)
        stats=self.service._period_stats_at(now)
        self.assertAlmostEqual(stats['today_m3'],.115)
        self.assertAlmostEqual(stats['cost_today'],10.904)
        chart=self.service.chart_buckets('hour','2024-12-16')
        self.assertAlmostEqual(chart['total_m3'],.115)
        self.assertAlmostEqual(chart['total_cost_dkk'],10.904)
        self.assertTrue(all(chart['estimated'][h] for h in range(16,23)))
        self.assertAlmostEqual(sum(v or 0 for v in chart['water_m3']),.115)
        self.assertEqual(self.service.db.execute('SELECT COUNT(*) FROM readings').fetchone()[0],2)

if __name__=='__main__': unittest.main()
