"""Frozen descriptive features and uncalibrated research reference; no fitted parameters."""
import math, statistics
from datetime import datetime

VERSION = 'v2-20260906'
POLICY = {'snapshot_max_age':18, 'source_max_age':10, 'min_history_seconds':300,
          'min_edge_after_costs':.04, 'exit_fee_reserve':.0175, 'uncertainty_reserve':.02,
          'max_spread':.04, 'max_budget':20, 'cash_fraction':.02,
          'kelly_fraction':.10, 'max_model_adjustment':.05,
          'stop_distance':.12, 'profit_distance':.18, 'min_seconds_left':75}

def clamp(x,lo,hi): return min(hi,max(lo,x))
def at(series,t):
    points=[x for x in series if x['time']<=t]
    return points[-1] if points else None
def delta(series,now,seconds):
    old=at(series,now-seconds)
    return series[-1]['value']-old['value'] if series and old and now-seconds-old['time']<=10 else None
def book_features(b,now):
    asks=sorted((x for x in b.get('asks',[]) if float(x['size'])>0),key=lambda x:float(x['price']))
    bids=sorted((x for x in b.get('bids',[]) if float(x['size'])>0),key=lambda x:float(x['price']),reverse=True)
    if not asks or not bids: return {'valid':False}
    ask,bid=float(asks[0]['price']),float(bids[0]['price'])
    ad=sum(float(x['size']) for x in asks if float(x['price'])<=ask+.02)
    bd=sum(float(x['size']) for x in bids if float(x['price'])>=bid-.02)
    age=now-float(b['timestamp'])/1000
    return {'valid':-2<=age<=10 and 0<bid<=ask<1, 'age':round(age,3),
            'ask':ask,'bid':bid,'spread':round(ask-bid,4),'mid':(ask+bid)/2,
            'ask_shares_2c':ad,'bid_shares_2c':bd,
            'imbalance_2c':(bd-ad)/(bd+ad) if bd+ad else 0}

def calculate(twap,spots,books,epoch,now):
    hist=sorted({x['time']:{'time':x['time'],'value':float(x['value'])} for x in twap
                 if x['time']<=now and x.get('received_at',0)<=now}.values(),key=lambda x:x['time'])
    sh=[]
    for x in spots:
        try:
            t=datetime.fromisoformat(x['time'].replace('Z','+00:00')).timestamp()
            if t<=now and x['received_at']<=now:
                sh.append({'time':t,'value':float(x['price'])})
        except (ValueError,KeyError): pass
    sh=sorted({x['time']:x for x in sh}.values(),key=lambda x:x['time'])
    anchor=at(hist,epoch)
    if anchor and epoch-anchor['time']>5: anchor=None
    f={'version':VERSION,'as_of':now,'seconds_left':epoch+300-now,
       'books':{side:book_features(b,now) for side,b in books.items()},'ready':False}
    if not hist or not sh or not anchor: return dict(f,unready_reason='missing source or boundary anchor')
    f.update(twap_age=now-hist[-1]['time'],spot_age=now-sh[-1]['time'],
             history_seconds=sh[-1]['time']-sh[0]['time'],anchor=anchor['value'],
             twap=hist[-1]['value'],spot=sh[-1]['value'])
    f['twap_change']={str(s):delta(hist,now,s) for s in [15,30,60,120,300]}
    f['spot_change']={str(s):delta(sh,now,s) for s in [15,30,60,120,300]}
    # Non-overlapping, timestamp-bounded 15s samples. No future or gap interpolation.
    samples=[]
    for t in range(int(now)//15*15-600,int(now)//15*15+1,15):
        x=at(sh,t)
        samples.append((t,x['value']) if x and t-x['time']<=10 else None)
    changes=[b[1]-a[1] for a,b in zip(samples,samples[1:]) if a and b]
    if len(changes)<18: return dict(f,unready_reason='insufficient non-overlapping volatility samples')
    sigma15=max(statistics.pstdev(changes),1.0)
    left=max(0,f['seconds_left'])
    gap=f['spot']-f['twap']; displacement=f['twap']-anchor['value']
    momentum=f['spot_change']['60'] or 0
    drift=clamp(.15*momentum*min(left/60,2),-sigma15*2,sigma15*2)
    lead=.5*clamp(gap,-sigma15*4,sigma15*4)*min(left/60,1)
    sigma=max(4.0,sigma15*math.sqrt(max(left-20,30)/15))
    def prob(mean,sd): return clamp(.5+.8*(.5*(1+math.erf(mean/sd/math.sqrt(2)))-.5),.04,.96)
    p=prob(displacement+lead+drift,sigma)
    sensitivity=[prob(displacement+lead,sigma),prob(displacement+lead+drift,sigma*1.5)]
    recent=[x['value'] for x in sh if x['time']>=now-300]
    votes=[displacement,gap,momentum]
    f.update(vol_samples=len(changes),sigma15=sigma15,sigma_remaining=sigma,
             displacement=displacement,spot_twap_gap=gap,momentum_drift=drift,
             spot_lead=lead,p_reference=p,p_sensitivity=sensitivity,
             direction_votes_up=sum(x>0 for x in votes),direction_votes_down=sum(x<0 for x in votes),
             range_position_5m=(f['spot']-min(recent))/(max(recent)-min(recent)) if max(recent)>min(recent) else .5)
    f['ready']=f['history_seconds']>=300 and -2<=f['twap_age']<=10 and -2<=f['spot_age']<=10
    if not f['ready']:f['unready_reason']='history or source freshness gate'
    return f

def proposal(f,p_up,cash,rate=.07):
    """Return deterministic stake and limits; the agent explicitly authorizes each attempt."""
    side='Up' if p_up>=.5 else 'Down'; p=p_up if side=='Up' else 1-p_up
    b=f.get('books',{}).get(side,{})
    result={'action':'SKIP','side':side,'p_side':p}
    if not f.get('ready') or not b.get('valid'): return dict(result,gate='data_not_ready')
    if f['seconds_left']<75:return dict(result,gate='too_late')
    if abs(p_up-f['p_reference'])>.050001:return dict(result,gate='adjustment_too_large')
    if p<.55:return dict(result,gate='weak_direction')
    if f['direction_votes_up' if side=='Up' else 'direction_votes_down']<2:return dict(result,gate='conflicting_signals')
    if b['spread']>.040001:return dict(result,gate='wide_spread')
    if not .15<=b['ask']<=.78:return dict(result,gate='price_extreme')
    if b['imbalance_2c']<-.75:return dict(result,gate='strong_opposing_book')
    # Reserve one cent for adverse price movement, both buy and possible exit fees, uncertainty.
    limit=round(b['ask']+.01,2)
    cost=limit+rate*limit*(1-limit)
    edge=p-cost-POLICY['exit_fee_reserve']-POLICY['uncertainty_reserve']
    result.update(edge_after_reserves=edge,max_price=limit)
    if edge<POLICY['min_edge_after_costs']:return dict(result,gate='insufficient_edge')
    sensitive=[q if side=='Up' else 1-q for q in f['p_sensitivity']]
    if min(sensitive)<=cost:return dict(result,gate='fragile_probability')
    budget=round(min(20,float(cash)*.02,float(cash)*.10*(p-cost)/(1-cost)),2)
    if budget<5:return dict(result,gate='stake_too_small')
    if b['ask_shares_2c']*cost<budget or b['bid_shares_2c']*b['bid']<budget:
        return dict(result,gate='insufficient_near_depth')
    return dict(result,action='BUY',budget=budget,gate='passed',
                stop_loss=round(max(.01,b['ask']-.12),2),take_profit=round(min(.97,b['ask']+.18),2))
