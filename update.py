# Appends latest CNN Fear & Greed daily values (CNN API needs browser headers). Run daily.
import json,csv,urllib.request,datetime as t,os
P=os.path.expanduser(os.environ.get('FNG_DIR','~/fear-greed-history'))+'/cnn_fear_greed_daily.csv'
rows={r['date']:r for r in csv.DictReader(open(P))}
start=(t.date.today()-t.timedelta(days=30)).isoformat()
req=urllib.request.Request('https://production.dataviz.cnn.io/index/fearandgreed/graphdata/'+start,headers={'User-Agent':'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36','Referer':'https://www.cnn.com/','Origin':'https://www.cnn.com'})
d=json.load(urllib.request.urlopen(req,timeout=20))['fear_and_greed_historical']['data']
n=0
for r in d:
    k=t.datetime.utcfromtimestamp(r['x']/1000).date().isoformat()
    if k not in rows: n+=1
    rows[k]={'date':k,'fear_greed':round(r['y'],1),'source':'cnn_api'}
with open(P,'w') as f:
    w=csv.DictWriter(f,['date','fear_greed','source']); w.writeheader(); [w.writerow(rows[k]) for k in sorted(rows)]
print(t.datetime.now(),'added',n,'total',len(rows),'last',max(rows))
