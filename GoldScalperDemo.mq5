//+------------------------------------------------------------------+
//| GoldScalperDemo.mq5 - XAUUSD M1 scalper, DEMO accounts only      |
//+------------------------------------------------------------------+
#property strict
#property version "1.00"
#include <Trade\Trade.mqh>

input double RiskPercent    = 0.5;   // Risk per trade, % of equity
input double DailyLossPct   = 3.0;   // Stop for the day at this loss %
input int    MaxTradesDay   = 10;    // Max trades per day
input int    MaxSpreadPts   = 35;    // Max spread (points)
input double SL_ATR         = 1.5;   // Stop loss = ATR x
input double TP_ATR         = 2.0;   // Take profit = ATR x
input double BreakEvenATR   = 1.0;   // Move SL to entry after ATR x
input double TrailATR       = 1.2;   // Trailing distance ATR x
input int    StartHour      = 10;    // Trading from (broker server hour)
input int    EndHour        = 20;    // Trading until (broker server hour)
input long   Magic          = 26122801;
// Fill these in the EA window inside MT5. Never write the token in this file.
input string TgToken        = "";    // Telegram bot token
input string TgChatId       = "";    // Telegram chat ID

CTrade trade;
int hFast, hSlow, hTrendFast, hTrendSlow, hRsi, hAtr;
datetime lastBar = 0;

// Percent-encode text as UTF-8 for an HTTP form
string UrlEncode(const string text)
{
   uchar b[];
   int n = StringToCharArray(text, b, 0, WHOLE_ARRAY, CP_UTF8) - 1;
   string out = "";
   for(int i = 0; i < n; i++)
      out += StringFormat("%%%02X", b[i]);
   return out;
}

// Needs https://api.telegram.org in Tools > Options > Expert Advisors > WebRequest
void Notify(const string text)
{
   if(TgToken == "" || TgChatId == "" || MQLInfoInteger(MQL_TESTER)) return;
   string body = "chat_id=" + UrlEncode(TgChatId) + "&text=" + UrlEncode(text);
   char data[], result[];
   string resultHeaders;
   int n = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8) - 1;
   ArrayResize(data, n);
   ResetLastError();
   int code = WebRequest("POST", "https://api.telegram.org/bot" + TgToken + "/sendMessage",
                         "Content-Type: application/x-www-form-urlencoded\r\n",
                         5000, data, result, resultHeaders);
   if(code != 200) Print("Telegram failed: HTTP ", code, ", error ", GetLastError());
}

// Tell Telegram when one of this EA's positions closes
void OnTradeTransaction(const MqlTradeTransaction &trans,
                        const MqlTradeRequest &request,
                        const MqlTradeResult &result)
{
   if(trans.type != TRADE_TRANSACTION_DEAL_ADD || !HistoryDealSelect(trans.deal)) return;
   if(HistoryDealGetInteger(trans.deal, DEAL_MAGIC) != Magic ||
      HistoryDealGetString(trans.deal, DEAL_SYMBOL) != _Symbol ||
      HistoryDealGetInteger(trans.deal, DEAL_ENTRY) != DEAL_ENTRY_OUT) return;
   double pl = HistoryDealGetDouble(trans.deal, DEAL_PROFIT) +
               HistoryDealGetDouble(trans.deal, DEAL_SWAP) +
               HistoryDealGetDouble(trans.deal, DEAL_COMMISSION);
   Notify("⛔ خروج — " + _Symbol + "\n\nقیمت خروج: " +
          DoubleToString(HistoryDealGetDouble(trans.deal, DEAL_PRICE), _Digits) +
          "\nسود/ضرر: " + DoubleToString(pl, 2));
}

int OnInit()
{
   if(AccountInfoInteger(ACCOUNT_TRADE_MODE) != ACCOUNT_TRADE_MODE_DEMO)
   {
      Alert("This EA runs on DEMO accounts only.");
      return INIT_FAILED;
   }
   hFast      = iMA(_Symbol, PERIOD_M1, 9, 0, MODE_EMA, PRICE_CLOSE);
   hSlow      = iMA(_Symbol, PERIOD_M1, 21, 0, MODE_EMA, PRICE_CLOSE);
   hTrendFast = iMA(_Symbol, PERIOD_M15, 50, 0, MODE_EMA, PRICE_CLOSE);
   hTrendSlow = iMA(_Symbol, PERIOD_M15, 200, 0, MODE_EMA, PRICE_CLOSE);
   hRsi       = iRSI(_Symbol, PERIOD_M1, 14, PRICE_CLOSE);
   hAtr       = iATR(_Symbol, PERIOD_M5, 14);
   if(hFast == INVALID_HANDLE || hSlow == INVALID_HANDLE || hTrendFast == INVALID_HANDLE ||
      hTrendSlow == INVALID_HANDLE || hRsi == INVALID_HANDLE || hAtr == INVALID_HANDLE)
      return INIT_FAILED;
   trade.SetExpertMagicNumber(Magic);
   trade.SetTypeFillingBySymbol(_Symbol);
   trade.SetDeviationInPoints(20);
   Notify("ربات MT5 وصل شد ✅ (حساب دمو)");
   return INIT_SUCCEEDED;
}

bool Read(int handle, int shift, double &value)
{
   double b[1];
   if(CopyBuffer(handle, 0, shift, 1, b) != 1) return false;
   value = b[0];
   return true;
}

double Price(double p)
{
   double tick = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   return NormalizeDouble(MathRound(p / tick) * tick, _Digits);
}

datetime DayStart()
{
   return StringToTime(TimeToString(TimeCurrent(), TIME_DATE));
}

// Equity at the start of the day survives a restart
bool DailyLimitHit()
{
   string key = "GSD_" + IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN)) + "_" +
                TimeToString(TimeCurrent(), TIME_DATE);
   if(!GlobalVariableCheck(key))
      GlobalVariableSet(key, AccountInfoDouble(ACCOUNT_EQUITY));
   if(GlobalVariableCheck(key + "_stop")) return true;
   double start = GlobalVariableGet(key);
   if(AccountInfoDouble(ACCOUNT_EQUITY) <= start * (1.0 - DailyLossPct / 100.0))
   {
      GlobalVariableSet(key + "_stop", 1);
      return true;
   }
   return false;
}

int TradesToday()
{
   int count = 0;
   if(!HistorySelect(DayStart(), TimeCurrent() + 60)) return MaxTradesDay;
   for(int i = HistoryDealsTotal() - 1; i >= 0; i--)
   {
      ulong d = HistoryDealGetTicket(i);
      if(HistoryDealGetInteger(d, DEAL_MAGIC) == Magic &&
         HistoryDealGetInteger(d, DEAL_ENTRY) == DEAL_ENTRY_IN)
         count++;
   }
   return count;
}

void Manage(bool closeAll)
{
   double atr;
   bool haveAtr = Read(hAtr, 1, atr);
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol ||
         PositionGetInteger(POSITION_MAGIC) != Magic) continue;
      if(closeAll) { trade.PositionClose(ticket); continue; }
      if(!haveAtr) continue;

      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      double open = PositionGetDouble(POSITION_PRICE_OPEN);
      double sl = PositionGetDouble(POSITION_SL);
      double tp = PositionGetDouble(POSITION_TP);
      double now = SymbolInfoDouble(_Symbol, buy ? SYMBOL_BID : SYMBOL_ASK);
      double gain = buy ? now - open : open - now;
      if(gain < BreakEvenATR * atr) continue;

      double trail = buy ? now - TrailATR * atr : now + TrailATR * atr;
      double target = buy ? MathMax(open, trail) : MathMin(open, trail);
      target = Price(target);
      double minDist = SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * _Point;
      if(MathAbs(now - target) <= minDist) continue;
      double step = 10 * _Point;
      if(sl == 0 || (buy && target > sl + step) || (!buy && target < sl - step))
         trade.PositionModify(ticket, target, tp);
   }
}

double Lots(ENUM_ORDER_TYPE type, double entry, double sl)
{
   double lossOneLot;
   if(!OrderCalcProfit(type, _Symbol, 1.0, entry, sl, lossOneLot) || lossOneLot >= 0) return 0;
   double risk = AccountInfoDouble(ACCOUNT_EQUITY) * RiskPercent / 100.0;
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double lots = MathFloor(risk / -lossOneLot / step) * step;
   // If even the minimum lot risks too much, skip the trade
   if(lots < SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN)) return 0;
   return MathMin(lots, SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX));
}

void OnTick()
{
   if(DailyLimitHit()) { Manage(true); return; }
   Manage(false);

   datetime bar = iTime(_Symbol, PERIOD_M1, 0);
   if(bar == lastBar) return;
   lastBar = bar;

   MqlDateTime t;
   TimeToStruct(TimeCurrent(), t);
   if(t.hour < StartHour || t.hour >= EndHour) return;
   if(SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) > MaxSpreadPts) return;
   if(PositionSelect(_Symbol)) return;          // one position at a time
   if(TradesToday() >= MaxTradesDay) return;

   double f1, f2, s1, s2, tf, ts, rsi, atr;
   if(!Read(hFast, 1, f1) || !Read(hFast, 2, f2) || !Read(hSlow, 1, s1) || !Read(hSlow, 2, s2) ||
      !Read(hTrendFast, 1, tf) || !Read(hTrendSlow, 1, ts) ||
      !Read(hRsi, 1, rsi) || !Read(hAtr, 1, atr)) return;

   bool buy  = f2 <= s2 && f1 > s1 && tf > ts && rsi > 50 && rsi < 70;
   bool sell = f2 >= s2 && f1 < s1 && tf < ts && rsi < 50 && rsi > 30;
   if(!buy && !sell) return;

   double entry = SymbolInfoDouble(_Symbol, buy ? SYMBOL_ASK : SYMBOL_BID);
   double sl = Price(buy ? entry - SL_ATR * atr : entry + SL_ATR * atr);
   double tp = Price(buy ? entry + TP_ATR * atr : entry - TP_ATR * atr);
   double lots = Lots(buy ? ORDER_TYPE_BUY : ORDER_TYPE_SELL, entry, sl);
   if(lots <= 0) return;

   bool ok = buy ? trade.Buy(lots, _Symbol, 0, sl, tp, "GSD")
                 : trade.Sell(lots, _Symbol, 0, sl, tp, "GSD");
   uint code = trade.ResultRetcode();
   if(!ok || (code != TRADE_RETCODE_DONE && code != TRADE_RETCODE_PLACED))
   {
      Print("Order failed: ", code, " ", trade.ResultRetcodeDescription());
      return;
   }
   Notify((buy ? "📌 خرید باز شد 🟢 — " : "📌 فروش باز شد 🔴 — ") + _Symbol +
          "\n\nورود: " + DoubleToString(trade.ResultPrice() > 0 ? trade.ResultPrice() : entry, _Digits) +
          "\nحد ضرر: " + DoubleToString(sl, _Digits) +
          "\nحد سود: " + DoubleToString(tp, _Digits) +
          "\nحجم: " + DoubleToString(lots, 2));
}
//+------------------------------------------------------------------+
