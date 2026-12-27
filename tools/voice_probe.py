import os,sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from src import tts
from src.config import load_config
cfg=load_config()
out=Path("voice_probe_out")
out.mkdir(exist_ok=True)
for i,word in enumerate(["التَّحْذِيرْ","التَّحْذِير","التَّحْذِيرْ"]):
 text = "كَيْفَ قَرَأَ لِقَاءْ مَكِّيْ هَذَا "+word+"؟" if i<2 else "كَيْفَ نَعْرِفُ بَعْدَ سِتَّةِ أَشْهُرٍ أَنَّ قَرَارَ السِّلَاحِ صَارَ بِيَدِ الدَّوْلَهْ؟"
 r=tts.el_synthesize(text,"s7VusoUfleDWGRQNqsF6",cfg,os.environ[tts.EL_KEY_VAR],extra={"voice_settings":{"stability":0.36,"style":0.27,"similarity_boost":0.75}})
 assert r["ok"]
 (out/f"{i}.mp3").write_bytes(r["audio"])
