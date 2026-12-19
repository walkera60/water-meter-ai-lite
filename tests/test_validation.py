import unittest
from water_meter_ai_lite.validation import validate_value

class ValidationTests(unittest.TestCase):
    def test_first_and_confidence_gates(self):
        self.assertFalse(validate_value(12,.9,None,60,60,.7)[0])
        self.assertTrue(validate_value(12,.9,None,60,60,.7,False)[0])
        self.assertEqual(validate_value(12,.5,(12,0),60,60,.7)[1],"confidence below threshold")
    def test_decrease_and_maximum_flow(self):
        self.assertEqual(validate_value(11.9,.9,(12,0),60,60,.7)[1],"meter value decreased")
        self.assertEqual(validate_value(12.1,.9,(12,0),60,60,.7)[1],"rise exceeds configured maximum flow")
        self.assertFalse(validate_value(12.0005,.9,(12,0),60,60,.7)[0])
    def test_flow_limit_uses_elapsed_time(self):
        self.assertTrue(validate_value(12.06,.9,(12,0),60,60,.7)[0])
        self.assertFalse(validate_value(12.06,.9,(12,0),30,60,.7)[0])

    def test_meter_liter_steps_and_rejections(self):
        previous=(48.745,0)
        self.assertEqual(validate_value(48.744,.99,previous,300,60,.7)[1],"meter value decreased")
        self.assertEqual(validate_value(48.745,.99,previous,300,60,.7),(True,None))
        self.assertEqual(validate_value(48.750,.99,previous,300,60,.7),(True,None))
        self.assertEqual(validate_value(49.100,.99,previous,300,60,.7)[1],"rise exceeds configured maximum flow")

if __name__=="__main__": unittest.main()
