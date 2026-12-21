/* Bestelltermine im Browser: dieselben Regeln wie server/services/slots.py.
   Gerechnet wird in Kieler Ortszeit ohne Zeitzone. Date dient nur als UTC-Kalender,
   damit Zeitzone und Sommerzeit des Browsers keine Rolle spielen.
   Der Server prüft jede Bestellung trotzdem selbst. */
(function(root){
  'use strict';
  var DAY=864e5,MIN=6e4;
  var DEFAULTS={lead_hours:48,slot_start:'00:00',slot_end:'23:45',slot_step_min:15,time_required:false,
    days_shown:21,max_days:365,decision_start:'08:00',decision_end:'18:00'};

  function pad(n){return (n<10?'0':'')+n;}
  function toMin(s){var m=/^([01][0-9]|2[0-3]):([0-5][0-9])$/.exec(s||'');return m?(+m[1])*60+(+m[2]):null;}
  function hhmm(min){return pad(Math.floor(min/60))+':'+pad(min%60);}
  /* 'YYYY-MM-DD' oder 'YYYY-MM-DDTHH:MM' -> Millisekunden im UTC-Kalender, sonst NaN */
  function parse(s){
    var m=/^([0-9]{4})-([0-9]{2})-([0-9]{2})(?:T([0-9]{2}):([0-9]{2}))?$/.exec(s||'');
    if(!m)return NaN;
    var ms=Date.UTC(+m[1],+m[2]-1,+m[3],+(m[4]||0),+(m[5]||0));
    return isoDate(ms)===s.slice(0,10)?ms:NaN;
  }
  function isoDate(ms){var d=new Date(ms);return d.getUTCFullYear()+'-'+pad(d.getUTCMonth()+1)+'-'+pad(d.getUTCDate());}
  function startOfDay(ms){return Math.floor(ms/DAY)*DAY;}

  function times(cfg){
    var out=[],s=toMin(cfg.slot_start),e=toMin(cfg.slot_end),st=cfg.slot_step_min;
    for(var m=s;m<=e;m+=st)out.push(hhmm(m));
    return out;
  }
  /* freie Uhrzeiten eines Tages; am ersten Tag nur die nach Ablauf der Vorlaufzeit */
  function timesFor(cfg,dateStr,now){
    var day=parse(dateStr),earliest=now+cfg.lead_hours*36e5;
    return times(cfg).filter(function(t){return day+toMin(t)*MIN>=earliest;});
  }
  /* die nächsten buchbaren Tage als 'YYYY-MM-DD'; Tage ohne freie Uhrzeit fallen weg */
  function bookableDays(cfg,now,count){
    var out=[],today=startOfDay(now);
    count=count||cfg.days_shown;
    for(var i=0;out.length<count&&i<=cfg.max_days;i++){
      var d=isoDate(today+i*DAY);
      if(timesFor(cfg,d,now).length)out.push(d);
    }
    return out;
  }
  /* null, wenn der Termin gültig ist, sonst 'date' | 'time' | 'time_required' | 'lead' | 'far'.
     Ohne Uhrzeit zählt die erste Uhrzeit des Tages; ist sie zu früh, aber später am Tag noch
     etwas frei, fehlt die Uhrzeit ('time_required'). */
  function check(cfg,now,dateStr,timeStr){
    var day=parse(dateStr);
    if(!dateStr||isNaN(day))return 'date';
    var all=times(cfg);
    if(timeStr&&all.indexOf(timeStr)<0)return 'time';
    if(!timeStr&&cfg.time_required)return 'time_required';
    if(day+toMin(timeStr||all[0])*MIN<now+cfg.lead_hours*36e5)
      return !timeStr&&timesFor(cfg,dateStr,now).length?'time_required':'lead';
    if((day-startOfDay(now))/DAY>cfg.max_days)return 'far';
    return null;
  }

  var api={DEFAULTS:DEFAULTS,toMin:toMin,hhmm:hhmm,parse:parse,isoDate:isoDate,times:times,
    timesFor:timesFor,bookableDays:bookableDays,check:check};
  if(typeof module==='object'&&module.exports)module.exports=api;else root.DonsSlots=api;
})(this);
