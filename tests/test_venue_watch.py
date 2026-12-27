import unittest
from scholar_alert_reader import core
from scholar_alert_reader.ranking import scorer
class VenueWatchTests(unittest.TestCase):
 def score(self,title,source):
  p=core.Paper(id='x',title=title,authors_source=source,snippet='',url='',scholar_url='',first_seen='',last_seen='',alerts=[],occurrences=1)
  r=scorer.score_paper(p,{'watch_venues':[{'term':'Nature','weight':3},{'term':'Nature Communications','weight':3}], 'venue_topic_terms':['DAS','surface wave']},None,None,[])
  return sum(c.value for c in r.components if c.name=='watch_venues')
 def test_topic_required(self):self.assertEqual(self.score('Cell biology','A Smith - Nature, 2026'),0)
 def test_topic_and_exact_venue(self):self.assertEqual(self.score('DAS fault imaging','A Smith - Nature Communications, 2026'),3)
 def test_no_generic_science_or_title_promotion(self):self.assertEqual(self.score('Nature of DAS imaging','A Smith - Nature Methods, 2026'),0)
 def test_das_is_token(self):self.assertEqual(self.score('Dastardly cells','A Smith - Nature, 2026'),0)
if __name__=='__main__':unittest.main()
