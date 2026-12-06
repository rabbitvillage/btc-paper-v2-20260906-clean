"""Bounded public-data paper experiment. No authenticated/trading HTTP methods exist."""
import concurrent.futures, hashlib, json, math, os, statistics, threading, time, urllib.request
from collections import deque
from features import calculate, proposal, POLICY, VERSION
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path

D = Decimal
UA = {'User-Agent': 'BTC-paper-research/1.0', 'Accept': 'application/json'}
ALLOWED = ('https://gamma-api.polymarket.com/events/slug/btc-updown-5m-',
           'https://clob.polymarket.com/book?token_id=',
           'https://api.exchange.coinbase.com/products/BTC-USD/ticker')

def get(url):
    if not any(url.startswith(x) for x in ALLOWED):
        raise ValueError('Non-public or unapproved route')
    request = urllib.request.Request(url, headers=UA, method='GET')
    with urllib.request.urlopen(request, timeout=6) as r:
        if not any(r.url.startswith(x) for x in ALLOWED):
            raise ValueError('Unapproved redirect')
        return json.load(r)

def fee(q, p, rate):
    return (q * rate * p * (1-p)).quantize(D('.00001'), rounding=ROUND_HALF_UP)

def fill(book, side, amount, limit, rate, now):
    """Buy amount is fee-inclusive budget; sell amount is shares. Never invent liquidity."""
    if now - float(book['timestamp']) / 1000 > 12 or float(book['timestamp']) / 1000 > now+2:
        raise ValueError('Stale or future book')
    levels = sorted(book['asks' if side == 'BUY' else 'bids'],
                    key=lambda x: D(x['price']), reverse=side == 'SELL')
    left, total, cash, fees, legs = D(str(amount)), D(0), D(0), D(0), []
    for level in levels:
        p, visible = D(level['price']), D(level['size'])
        if not (0 < p < 1) or visible <= 0:
            continue
        if (side == 'BUY' and p > limit) or (side == 'SELL' and p < limit):
            break
        unit = p + rate*p*(1-p)
        q = min(visible, left/unit if side == 'BUY' else left).quantize(D('.0001'), rounding=ROUND_DOWN)
        if q <= 0:
            break
        f = fee(q, p, rate)
        value = q*p + f if side == 'BUY' else q*p-f
        # Rounded fees may exceed a budget by a fraction of a cent.
        if side == 'BUY' and value > left:
            q -= D('.0001')
            if q <= 0:
                break
            f, value = fee(q, p, rate), q*p+fee(q, p, rate)
        legs.append({'price':str(p), 'shares':str(q), 'fee':str(f)})
        total += q
        cash += value
        fees += f
        left -= value if side == 'BUY' else q
        if left <= D('.00001'):
            break
    if side == 'BUY' and total < D(str(book.get('min_order_size', '5'))):
        raise ValueError('Below minimum size or insufficient depth')
    if total == 0:
        raise ValueError('No executable liquidity')
    return {'shares':str(total), 'cash':str(cash), 'fee':str(fees), 'legs':legs,
            'book_timestamp':book['timestamp'], 'partial':left>D('.001')}

class Runner:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.inbox = self.root/'inbox'
        self.inbox.mkdir(exist_ok=True)
        if (self.root/'events.jsonl').exists() and (self.root/'events.jsonl').stat().st_size:
            raise ValueError('Refuse to restart an existing experiment ledger')
        self.logfile = open(self.root/'events.jsonl','a',buffering=1)
        self.lock = threading.Lock()
        self.history = deque(maxlen=2400)
        self.spot_history = deque(maxlen=400)
        self.latest_features = {}
        self.pending_decision = None
        self.books, self.markets, self.rounds, self.processed = {}, {}, {}, set()
        self.cash = D(1000)
        self.start = None
        self.stop = threading.Event()
        self.last_error = None
        self.seq, self.prevhash = 0, '0'*64
        lines = (self.root/'events.jsonl').read_text().splitlines()
        if lines:
            last = json.loads(lines[-1])
            self.seq, self.prevhash = last['seq'], last['sha256']
        self.log('started', {'initial_cash':'1000','paper_only':True,'version':VERSION,'policy':POLICY})

    def log(self, kind, data):
        with self.lock:
            self.seq += 1
            entry = {'seq':self.seq, 'received_at':time.time(), 'kind':kind, 'data':data,
                     'previous_sha256':self.prevhash}
            raw = json.dumps(entry, sort_keys=True, separators=(',',':'), ensure_ascii=False)
            self.prevhash = hashlib.sha256(raw.encode()).hexdigest()
            entry['sha256'] = self.prevhash
            self.logfile.write(json.dumps(entry,ensure_ascii=False)+'\n')
            return self.seq

    def ws(self):
        import websocket
        while not self.stop.is_set():
            try:
                ws = websocket.create_connection('wss://ws-live-data.polymarket.com', timeout=2)
                ws.send(json.dumps({'action':'subscribe','subscriptions':[
                    {'topic':'crypto_prices_twap_sixty','type':'update','filters':'{"symbol":"btc/usd"}'}]}))
                self.log('stream_connected', {})
                ping = 0
                while not self.stop.is_set():
                    if time.time()-ping >= 5:
                        ws.send('PING'); ping=time.time()
                    try:
                        opcode, raw = ws.recv_data()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if opcode == websocket.ABNF.OPCODE_CLOSE:
                        raise ValueError('Stream closed')
                    if not raw or raw in (b'PONG',b'PING','PONG','PING'):
                        continue
                    x = json.loads(raw)
                    p = x.get('payload', {})
                    if x.get('topic') != 'crypto_prices_twap_sixty' or p.get('symbol') != 'btc/usd':
                        continue
                    if x.get('type') != 'update' or 'timestamp' not in p:
                        continue
                    value = str(D(p['full_accuracy_value'])/D(10**18)) if p.get('full_accuracy_value') else str(p['value'])
                    tick = {'time':float(p['timestamp'])/1000,'value':value,'received_at':time.time()}
                    with self.lock:
                        self.history.append(tick)
                    self.last_error = None
                    self.log('twap60', {'tick':tick,'raw':x})
                ws.close()
            except Exception as e:
                self.last_error = 'stream: '+str(e)
                self.log('stream_error', {'error':str(e)})
                self.stop.wait(3)

    def market(self, epoch, refresh=False):
        if epoch in self.markets and not refresh:
            return self.markets[epoch]
        e = get(ALLOWED[0]+str(epoch))
        m = e['markets'][0]
        start = datetime.fromisoformat(m['eventStartTime'].replace('Z','+00:00')).timestamp()
        end = datetime.fromisoformat(m['endDate'].replace('Z','+00:00')).timestamp()
        outcomes = json.loads(m['outcomes'])
        if start != epoch or end != epoch+300 or set(outcomes) != {'Up','Down'}:
            raise ValueError('Unexpected five-minute market')
        if 'btc-usd-twap-60s' not in m['resolutionSource'] or m['feeSchedule']['exponent'] != 1:
            raise ValueError('Unsupported source or fee curve')
        parsed = {'epoch':epoch,'end':epoch+300,'slug':e['slug'],'id':m['id'],
                  'tokens':dict(zip(outcomes,json.loads(m['clobTokenIds']))),
                  'fee_rate':str(m['feeSchedule']['rate']),'rules':m['description'],
                  'closed':m['closed'],'accepting':m.get('acceptingOrders',False),
                  'prices':dict(zip(outcomes,json.loads(m['outcomePrices']))),
                  'resolution_status':m.get('umaResolutionStatus')}
        self.markets[epoch] = parsed
        self.log('market', {'parsed':parsed,'raw':e})
        return parsed

    def round(self, epoch):
        return self.rounds.setdefault(epoch, {'epoch':epoch,'round':(epoch-self.start)//300+1,
               'predictions':[], 'actions':[], 'position':None,'result':None,'spent':'0','returned':'0'})

    def transact(self, r, action, side=None, amount=None, limit=None, reason=''):
        m = self.market(r['epoch'])
        p = r['position']
        if action == 'SELL':
            if not p or D(p['shares']) <= 0:
                raise ValueError('No position')
            side, amount = p['side'], p['shares']
        token = m['tokens'][side]
        before = time.time()
        book = get(ALLOWED[1]+token)
        if str(book['asset_id']) != token or time.time()-before>8:
            raise ValueError('Wrong token or slow snapshot')
        if time.time() >= r['epoch']+300-2:
            raise ValueError('Market deadline reached')
        if action == 'BUY':
            with self.lock: hist=list(self.history)
            freshbooks=dict(self.books); freshbooks[side]=book
            fresh=calculate(hist,list(self.spot_history),freshbooks,r['epoch'],time.time())
            d=self.pending_decision
            if not d or time.time()-d['evidence']['written_at']>18:
                raise ValueError('Decision evidence expired before fill')
            check=proposal(fresh,float(d['p_up']),float(self.cash),float(m['fee_rate']))
            if check['action']!='BUY' or check['side']!=side:
                raise ValueError('Fresh feature gate: '+check['gate'])
            if D(str(amount))>min(D(20),self.cash*D('.02')):
                raise ValueError('Two percent / twenty dollar cap')
            self.log('entry_feature_check',{'epoch':r['epoch'],'features':fresh,'proposal':check})
        if action == 'SELL' and reason.startswith('agent_precommitted_'):
            current=max((D(x['price']) for x in book['bids']),default=D(0))
            if 'take_profit' in reason and current<D(p['take_profit']):
                raise ValueError('Profit trigger no longer executable')
            if 'stop_loss' in reason and current>D(p['stop_loss']):
                raise ValueError('Stop trigger no longer present')
        result = fill(book,action,amount,D(str(limit)),D(m['fee_rate']),time.time())
        if action == 'BUY':
            if p is not None:
                raise ValueError('One entry per round')
            if D(result['cash']) > self.cash or D(result['cash']) > D(50):
                raise ValueError('Budget exceeded')
            self.cash -= D(result['cash'])
            r['spent'] = result['cash']
            r['position'] = {'side':side,'shares':result['shares'],'entry_cash':result['cash'],
                             'take_profit':None,'stop_loss':None}
        else:
            self.cash += D(result['cash'])
            p['shares'] = str(D(p['shares'])-D(result['shares']))
            r['returned'] = str(D(r['returned'])+D(result['cash']))
        event = {'action':action,'side':side,'time':time.time(),'reason':reason,'fill':result,'paper_only':True}
        r['actions'].append(event)
        self.log('paper_fill', {'epoch':r['epoch'],'event':event,'book':book,'cash':str(self.cash)})

    def decisions(self, epoch):
        for f in sorted(self.inbox.glob('*.json')):
            if f.name in self.processed:
                continue
            self.processed.add(f.name)
            try:
                d = json.loads(f.read_text())
                self.log('agent_decision_received',d)
                now = time.time()
                if d['epoch'] != epoch or not (self.start <= epoch < self.start+3000):
                    raise ValueError('Decision for wrong round')
                if not (0<=now-float(d['created_at'])<=18) or now > epoch+285:
                    raise ValueError('Expired decision')
                r = self.round(epoch)
                if not 0<=float(d['p_up'])<=1 or not d['reason']:
                    raise ValueError('Invalid probability or missing rationale')
                if not (0<=now-d['evidence']['written_at']<=18):
                    raise ValueError('Stale evidence at decision receipt')
                r['predictions'].append(d)
                self.pending_decision=d
                action = d['action']
                if action == 'BUY':
                    if not (0<D(str(d['budget']))<=min(D(50),self.cash*D('.05'))):
                        raise ValueError('Five percent cash cap')
                    tp, sl = D(str(d['take_profit'])), D(str(d['stop_loss']))
                    if not (0<sl<D(str(d['max_price']))<tp<1):
                        raise ValueError('Invalid exit bounds')
                    self.transact(r,'BUY',d['side'],d['budget'],d['max_price'],d['reason'])
                    pos=r['position']
                    buy=r['actions'][-1]['fill']
                    average=sum(D(l['price'])*D(l['shares']) for l in buy['legs'])/D(buy['shares'])
                    pos.update(take_profit=str(min(D('.97'),average+D('.18'))),
                               stop_loss=str(max(D('.01'),average-D('.12'))))
                    self.log('relative_exit_levels',{'epoch':epoch,'position':pos})
                elif action == 'SELL':
                    self.transact(r,'SELL',limit=d.get('min_price','.01'),reason=d['reason'])
                elif action not in ['HOLD','SKIP']:
                    raise ValueError('Unsupported action')
                self.log('decision_accepted',{'file':f.name,'epoch':epoch,'action':action})
            except Exception as e:
                self.log('decision_rejected',{'file':f.name,'error':str(e)})

    def exits(self, epoch):
        r = self.rounds.get(epoch)
        if not r or not r['position'] or D(r['position']['shares'])<=0:
            return
        p = r['position']
        b = self.books.get(p['side'])
        if not b or not b['bids']:
            return
        best = max(D(x['price']) for x in b['bids'])
        reason = 'agent_precommitted_take_profit' if best>=D(p['take_profit']) else (
                  'agent_precommitted_stop_loss' if best<=D(p['stop_loss']) else None)
        if reason:
            try:
                self.transact(r,'SELL',limit=p['take_profit'] if 'profit' in reason else '.001',reason=reason)
            except Exception as e:
                self.log('exit_failed',{'epoch':epoch,'error':str(e)})

    def settle(self):
        for epoch,r in self.rounds.items():
            if epoch+300 > time.time() or r['result']:
                continue
            try:
                m = self.market(epoch,refresh=True)
                winners = [s for s,p in m['prices'].items() if D(str(p))==1]
                if not m['closed'] or m['resolution_status']!='resolved' or len(winners)!=1:
                    continue
                winner = winners[0]
                p = r['position']
                payout = D(p['shares']) if p and p['side']==winner else D(0)
                self.cash += payout
                r['returned'] = str(D(r['returned'])+payout)
                if p: p['shares']='0'
                r['result']={'winner':winner,'payout':str(payout),'net_pnl':str(D(r['returned'])-D(r['spent'])),
                             'verified_at':time.time(),'source':'Gamma closed + resolved + exact binary payout'}
                self.log('settlement',{'epoch':epoch,'result':r['result'],'cash':str(self.cash)})
            except Exception as e:
                self.log('settlement_error',{'epoch':epoch,'error':str(e)})

    def snapshot(self, epoch, phase):
        with self.lock:
            hist = list(self.history)
        recent = [x for x in hist if x['time']>=time.time()-600]
        anchor = [x for x in hist if epoch-5<=x['time']<=epoch]
        anchor = max(anchor,key=lambda x:x['time']) if anchor else None
        prices = [float(x['value']) for x in recent]
        # Descriptive signal only, not a calibrated probability model.
        changes = {}
        for seconds in [30,60,120,300]:
            old = [x for x in recent if x['time']<=time.time()-seconds]
            changes[str(seconds)] = float(recent[-1]['value'])-float(old[-1]['value']) if recent and old else None
        viewbooks = {}
        for side,b in self.books.items():
            viewbooks[side]={'timestamp':b['timestamp'],'asks':sorted(b['asks'],key=lambda x:D(x['price']))[:4],
                             'bids':sorted(b['bids'],key=lambda x:D(x['price']),reverse=True)[:4]}
        state = {'written_at':time.time(),'phase':phase,'start':self.start,'end':self.start+3000 if self.start else None,
                 'current_epoch':epoch,'cash':str(self.cash),'rounds':list(self.rounds.values()),
                 'market':self.markets.get(epoch),'books':viewbooks,
                 'twap60':recent[-1] if recent else None,'anchor_approx':anchor,
                 'anchor_note':'Nearest observation at or before boundary, max 5s; descriptive only, Gamma settles.',
                 'changes_usd':changes,'range_10m':[min(prices),max(prices)] if prices else None,
                 'twap_samples':len(recent),'coinbase':self.spot_history[-1] if self.spot_history else None,
                 'features':self.latest_features,'last_error':self.last_error,'event_seq':self.seq,'event_sha256':self.prevhash}
        tmp = self.root/'state.tmp'
        tmp.write_text(json.dumps(state,ensure_ascii=False,indent=2))
        tmp.replace(self.root/'state.json')

    def run(self):
        threading.Thread(target=self.ws,daemon=True).start()
        last_epoch, last_settle = None, 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            while True:
                began=time.time()
                epoch=int(began)//300*300
                if self.start is None and (self.root/'arm.json').exists():
                    arm=json.loads((self.root/'arm.json').read_text())
                    if arm['start']%300 or arm['start']<began+20:
                        self.log('arm_rejected',arm)
                        raise ValueError('Start must be a future aligned boundary')
                    self.start=arm['start']; self.log('armed',arm)
                phase = 'WARMUP' if self.start is None or began<self.start else ('RUNNING' if began<self.start+3000 else 'SETTLING')
                try:
                    if epoch != last_epoch:
                        self.books={}
                        if phase!='SETTLING': self.market(epoch)
                        last_epoch=epoch
                    if phase!='SETTLING':
                        m=self.market(epoch)
                        futures={s:pool.submit(get,ALLOWED[1]+token) for s,token in m['tokens'].items()}
                        spot=pool.submit(get,ALLOWED[2])
                        for s,f in futures.items():
                            self.books[s]=f.result()
                        self.log('book_snapshot',{'epoch':epoch,'books':self.books})
                        c=spot.result(); c['received_at']=time.time()
                        self.spot_history.append(c); self.log('coinbase',c)
                    with self.lock: hist=list(self.history)
                    self.latest_features=calculate(hist,list(self.spot_history),self.books,epoch,time.time())
                    if phase=='RUNNING':
                        r=self.round(epoch)
                        if not r.get('opening_reference') and self.latest_features.get('ready'):
                            r['opening_reference']=self.latest_features.copy()
                            self.log('opening_reference',{'epoch':epoch,'features':self.latest_features})
                        self.decisions(epoch)
                        self.exits(epoch)
                    if time.time()-last_settle>=25:
                        self.settle(); last_settle=time.time()
                    self.snapshot(epoch,phase)
                    if phase=='SETTLING' and (all(r['result'] for r in self.rounds.values()) or began>self.start+4200):
                        self.log('completed',{'cash':str(self.cash),'rounds':len(self.rounds)})
                        self.snapshot(epoch,'COMPLETE' if all(r['result'] for r in self.rounds.values()) else 'PENDING_SETTLEMENT')
                        break
                except Exception as e:
                    self.last_error=str(e); self.log('loop_error',{'error':str(e)})
                    self.snapshot(epoch,phase)
                self.stop.wait(max(.1,4-(time.time()-began)))
        self.stop.set()

if __name__=='__main__':
    import sys
    Runner(sys.argv[1]).run()
