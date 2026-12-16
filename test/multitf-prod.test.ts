import { test } from 'node:test';
import assert from 'node:assert/strict';
import './setup-env';
import { BinanceRestClient, isPostOnlyReject } from '../src/api/rest-client';
import { BnbFeeMonitor } from '../src/api/bnb-fees';
import { BinanceWSClient } from '../src/api/ws-client';
import { parseBrainHandshake } from '../src/brain-handshake';
import type { Execution, SymbolFilters } from '../src/api/execution';

function makeFilters(over: Partial<SymbolFilters> = {}): SymbolFilters {
    return {
        baseAsset: 'ETH',
        quoteAsset: 'USDT',
        stepSize: '0.0001',
        minQty: 0.0001,
        maxQty: 1000,
        tickSize: '0.01',
        minNotional: 5,
        quoteOrderQtyMarketAllowed: true,
        ...over,
    };
}

function makeExecution(over: Partial<Execution> = {}): Execution {
    return {
        orderId: 1,
        clientOrderId: 'CID_1',
        status: 'FILLED',
        executedQty: 0.05,
        quoteQty: 150,
        avgPrice: 3000,
        fills: [{ price: 3000, qty: 0.05, commission: 0.00018, commissionAsset: 'BNB' }],
        fees: { baseQty: 0, totalQuote: 0.1125, detail: '0.00018 BNB', unpriced: [] },
        ...over,
    };
}

function makeMockHttp(handlers: {
    get?: (url: string, cfg?: any) => any;
    post?: (url: string, data?: any, cfg?: any) => any;
    delete?: (url: string, cfg?: any) => any;
}) {
    const calls: Array<{ method: string; url: string }> = [];
    return {
        calls,
        http: {
            async get(url: string, cfg?: any) {
                calls.push({ method: 'GET', url });
                return { data: await handlers.get?.(url, cfg) };
            },
            async post(url: string, data?: any, cfg?: any) {
                calls.push({ method: 'POST', url });
                return { data: await handlers.post?.(url, data, cfg) };
            },
            async delete(url: string, cfg?: any) {
                calls.push({ method: 'DELETE', url });
                return { data: await handlers.delete?.(url, cfg) };
            },
        },
    };
}

const EXCHANGE_INFO_ETH = {
    symbols: [{
        symbol: 'ETHUSDT',
        baseAsset: 'ETH',
        quoteAsset: 'USDT',
        quoteOrderQtyMarketAllowed: true,
        filters: [
            { filterType: 'LOT_SIZE', minQty: '0.0001', maxQty: '1000', stepSize: '0.0001' },
            { filterType: 'PRICE_FILTER', tickSize: '0.01' },
            { filterType: 'NOTIONAL', minNotional: '5', applyMinToMarket: true },
        ],
    }],
};

test('isPostOnlyReject detecta el rechazo -2010 de LIMIT_MAKER', () => {
    const err = { response: { status: 400, data: { code: -2010, msg: 'Order would immediately match and take.' } } };
    assert.equal(isPostOnlyReject(err), true);
    assert.equal(isPostOnlyReject({ response: { data: { code: -2010, msg: 'Account has insufficient balance' } } }), false);
});

test('placeTakeProfitLimit coloca orden LIMIT GTC redondeada al tickSize y stepSize', async () => {
    const { http, calls } = makeMockHttp({
        get: (url) => {
            if (url.includes('exchangeInfo')) return EXCHANGE_INFO_ETH;
            return {};
        },
        post: (url) => {
            assert.match(url, /side=SELL/);
            assert.match(url, /type=LIMIT(&|$)/);
            assert.match(url, /timeInForce=GTC/);
            assert.match(url, /price=3360\.12/);
            assert.match(url, /quantity=0\.0500/);
            return { orderId: 901, clientOrderId: 'TP_1', price: '3360.12', origQty: '0.0500', status: 'NEW' };
        },
    });
    const rest = new BinanceRestClient(http, { sleep: async () => {} });
    const tp = await rest.placeTakeProfitLimit('ETHUSDT', 0.05009, 3360.129, 'TP_1');
    assert.equal(tp.orderId, 901);
    assert.equal(tp.price, 3360.12);
    assert.equal(calls.some(c => c.method === 'POST'), true);
});

test('placeMakerFirstBuy: llenado inmediato como LIMIT_MAKER (0 % fallback)', async () => {
    let postCount = 0;
    const { http } = makeMockHttp({
        get: (url) => {
            if (url.includes('exchangeInfo')) return EXCHANGE_INFO_ETH;
            if (url.includes('bookTicker')) return { bidPrice: '3000.00', askPrice: '3000.50' };
            if (url.includes('ticker/price')) return { price: '600.00' };
            return {};
        },
        post: (url) => {
            postCount++;
            assert.match(url, /type=LIMIT_MAKER/);
            return {
                orderId: 501,
                clientOrderId: 'M1',
                status: 'FILLED',
                executedQty: '0.0500',
                cummulativeQuoteQty: '150.00',
                fills: [{ price: '3000.00', qty: '0.0500', commission: '0.00018', commissionAsset: 'BNB' }],
            };
        },
    });
    const rest = new BinanceRestClient(http, { sleep: async () => {} });
    const exec = await rest.placeMakerFirstBuy('ETHUSDT', 150, 3000, { timeoutMs: 100, pollMs: 20, clientOrderId: 'M1' });
    assert.equal(postCount, 1);
    assert.equal(exec.executedQty, 0.05);
    assert.equal(exec.avgPrice, 3000);
});

test('placeMakerFirstBuy: rechazo Post-Only (-2010) dispara fallback MARKET inmediato', async () => {
    const types: string[] = [];
    const { http } = makeMockHttp({
        get: (url) => {
            if (url.includes('exchangeInfo')) return EXCHANGE_INFO_ETH;
            if (url.includes('bookTicker')) return { bidPrice: '3000.00', askPrice: '3000.01' };
            return {};
        },
        post: (url) => {
            if (url.includes('type=LIMIT_MAKER')) {
                types.push('LIMIT_MAKER');
                throw { response: { status: 400, data: { code: -2010, msg: 'Order would immediately match and take.' } } };
            }
            types.push('MARKET');
            return {
                orderId: 502,
                clientOrderId: 'FB1',
                status: 'FILLED',
                executedQty: '0.0500',
                cummulativeQuoteQty: '150.05',
                fills: [{ price: '3001.00', qty: '0.0500', commission: '0.11', commissionAsset: 'USDT' }],
            };
        },
    });
    const rest = new BinanceRestClient(http, { sleep: async () => {} });
    const exec = await rest.placeMakerFirstBuy('ETHUSDT', 150, 3000, { timeoutMs: 100, pollMs: 20 });
    assert.deepEqual(types, ['LIMIT_MAKER', 'MARKET']);
    assert.equal(exec.orderId, 502);
});

test('placeMakerFirstBuy: escape de precio cancela orden parcial y fusiona con fallback MARKET', async () => {
    let bookCalls = 0;
    let canceled = false;
    const { http } = makeMockHttp({
        get: (url) => {
            if (url.includes('exchangeInfo')) return EXCHANGE_INFO_ETH;
            if (url.includes('bookTicker')) {
                bookCalls++;
                // En el segundo check, el ask se escapó > +0.05 %
                return bookCalls === 1 ? { bidPrice: '3000.00', askPrice: '3000.50' } : { bidPrice: '3003.00', askPrice: '3004.00' };
            }
            if (url.includes('/v3/order')) {
                return { orderId: 601, clientOrderId: 'M601', status: canceled ? 'CANCELED' : 'PARTIALLY_FILLED', executedQty: '0.0200', cummulativeQuoteQty: '60.00' };
            }
            if (url.includes('/v3/myTrades')) {
                return [{ id: 1, price: '3000.00', qty: '0.0200', commission: '0.045', commissionAsset: 'USDT' }];
            }
            if (url.includes('ticker/price')) return { price: '3004.00' };
            return {};
        },
        post: (url) => {
            if (url.includes('type=LIMIT_MAKER')) {
                return { orderId: 601, clientOrderId: 'M601', status: 'NEW', executedQty: '0', cummulativeQuoteQty: '0', fills: [] };
            }
            // Fallback compra los ~90 USDT restantes
            assert.match(url, /quoteOrderQty=90\.00/);
            return {
                orderId: 602,
                clientOrderId: 'FB602',
                status: 'FILLED',
                executedQty: '0.0300',
                cummulativeQuoteQty: '90.00',
                fills: [{ price: '3000.00', qty: '0.0300', commission: '0.0675', commissionAsset: 'USDT' }],
            };
        },
        delete: () => {
            canceled = true;
            return { orderId: 601, status: 'CANCELED' };
        },
    });
    const rest = new BinanceRestClient(http, { sleep: async () => {} });
    const exec = await rest.placeMakerFirstBuy('ETHUSDT', 150, 3000, { timeoutMs: 200, pollMs: 20, maxChasePct: 0.0005 });
    assert.equal(canceled, true);
    assert.ok(Math.abs(exec.executedQty - 0.05) < 1e-9);
    assert.ok(Math.abs(exec.quoteQty - 150) < 1e-6);
});

test('BnbFeeMonitor auto-recarga BNB cuando baja del mínimo y respeta cooldown', async () => {
    let buys = 0;
    const notices: string[] = [];
    const rest = {
        async getFreeBalances() { return new Map([['BNB', 0.001], ['USDT', 100]]); },
        async getPrice() { return 600; },
        async marketBuy(sym: string, quote: number) {
            buys++;
            assert.equal(sym, 'BNBUSDT');
            assert.equal(quote, 10);
            return makeExecution({ quoteQty: 10, executedQty: 0.0166, avgPrice: 600 });
        },
    };
    const mon = new BnbFeeMonitor(rest, m => notices.push(m), {
        enabled: true, market: 'mainnet', minUsdt: 2, autoTopUpUsdt: 10, topUpCooldownMs: 60_000,
    });
    const first = await mon.checkBalance();
    assert.equal(buys, 1);
    assert.ok((first ?? 0) > 10);
    assert.match(notices[0]!, /AUTO-RECARGADO/);
    // Segunda llamada inmediata dentro del cooldown no vuelve a comprar
    await mon.checkBalance();
    assert.equal(buys, 1);
});

test('parseBrainHandshake acepta multitf_live y bnb_auto_topup_usdt', () => {
    const hs = parseBrainHandshake({
        market: 'mainnet', notional_usdt: 15, kline_interval: '1m', pay_fees_with_bnb: true,
        fee_per_side: 0.00075, v3_testnet: false, multitf_live: true, bnb_auto_topup_usdt: 10,
    }, 'mainnet');
    assert.equal(hs.multitfLive, true);
    assert.equal(hs.bnbAutoTopUpUsdt, 10);
    assert.equal(hs.klineInterval, '1m');
});

test('BinanceWSClient MULTITF_LIVE: BUY Maker-First + TP LIMIT nativo + ROLLOVER sin venta + PROTECTIVE_EXIT', async () => {
    let makerBuys = 0;
    let marketSells = 0;
    const tpPlaced: number[] = [];
    const canceledOrders: number[] = [];
    const brainCalls: string[] = [];

    const rest: any = {
        async getSymbolFilters() { return makeFilters({ baseAsset: 'ETH', stepSize: '0.0001', tickSize: '0.01' }); },
        invalidateSymbolFilters() {},
        async placeMakerFirstBuy(_sym: string, quote: number, refPx: number) {
            makerBuys++;
            return makeExecution({ orderId: 1001, executedQty: 0.05, quoteQty: quote, avgPrice: refPx });
        },
        async marketBuy() { throw new Error('no debe usar marketBuy directo con makerFirst'); },
        async placeTakeProfitLimit(_sym: string, _qty: string, tpPx: number) {
            const id = 2000 + tpPlaced.length + 1;
            tpPlaced.push(tpPx);
            return { orderId: id, clientOrderId: `TP_${id}`, price: tpPx, origQty: 0.05, status: 'NEW' };
        },
        async cancelOrder(_sym: string, orderId: number) {
            canceledOrders.push(orderId);
            return { orderId, status: 'CANCELED' };
        },
        async marketSell(_sym: string, qty: string) {
            marketSells++;
            return makeExecution({ orderId: 3001, executedQty: parseFloat(qty), quoteQty: 145, avgPrice: 2900 });
        },
        async getFreeBalances() { return new Map([['ETH', 0.05], ['USDT', 500]]); },
        async getPrice() { return 2900; },
        async getAvgPrice() { return 2900; },
        async lookupOrder() { return null; },
        async getOrder() { return { status: 'NEW' }; },
        async getMyTrades() { return []; },
        async tradesToExecution() { return makeExecution({}); },
    };

    const brain = {
        async ask(type: string) {
            brainCalls.push(type);
            if (type === 'sync_positions') return [];
            if (type === 'ledger_pending') return { status: 'logged' };
            if (type === 'ledger_open' || type === 'ledger_close') return { status: 'updated' };
            return { status: 'ok' };
        },
    };
    const ws = new BinanceWSClient(['ETHUSDT'], 150, {
        rest,
        brain,
        telegram: { async sendMessage() {} },
        createSocket: () => ({ on() {}, close() {} }),
        sleep: async () => {},
        klineInterval: '1m',
        multitf: { enabled: true, makerFirst: true },
    });

    // 1) BUY Maker-First + coloca TP LIMIT nativo #2001
    await ws.handleMultitfActions([{
        action: 'BUY', symbol: 'ETHUSDT', open_time: 1000, quote_usdt: 150,
        entry_price: 3000, tp_price: 3360, maker_first: true, tp_limit_native: true,
    }]);
    assert.equal(makerBuys, 1);
    assert.deepEqual(tpPlaced, [3360]);
    assert.equal(ws.getPosition('ETHUSDT')?.tpLimitOrderId, 2001);

    // 2) ROLLOVER sin comisión: cancela TP viejo #2001, coloca #2002 en 3420, NO vende
    await ws.handleMultitfActions([{
        action: 'ROLLOVER', symbol: 'ETHUSDT', open_time: 2000, new_tp_price: 3420,
    }]);
    assert.equal(marketSells, 0);
    assert.deepEqual(canceledOrders, [2001]);
    assert.deepEqual(tpPlaced, [3360, 3420]);
    assert.equal(ws.getPosition('ETHUSDT')?.rollovers, 1);
    assert.equal(ws.getPosition('ETHUSDT')?.tpLimitOrderId, 2002);

    // 3) PROTECTIVE_EXIT: cancela TP #2002 y vende a mercado
    await ws.handleMultitfActions([{
        action: 'PROTECTIVE_EXIT', symbol: 'ETHUSDT', open_time: 3000, ref_price: 2900, reason: 'SALIDA DE PROTECCIÓN',
    }]);
    assert.deepEqual(canceledOrders, [2001, 2002]);
    assert.equal(marketSells, 1);
    assert.equal(ws.getPosition('ETHUSDT'), undefined);
    assert.equal(brainCalls.includes('ledger_close'), true);
});
