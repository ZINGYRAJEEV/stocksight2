"""Callables for st.Page — each loads a real page from stocksight/pages via stocksight_page_loader."""

from __future__ import annotations


def page_stocksight() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("StockSight.py")


def page_watchlist_cross_scan() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Watchlist Cross-Scan.py")


def page_scan_history() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Scan History.py")


def page_portfolio() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Portfolio.py")


def page_finance_hub() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Finance Hub.py")


def page_market_report() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("U.S. Market Report.py")


def page_india_market_report() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("India Market Report.py")


def page_breakout_momentum() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Breakout Momentum.py")


def page_oversold_bounce() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Oversold Bounce.py")


def page_extreme_oversold() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Extreme Oversold.py")


def page_value_technical() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Value Technical.py")


def page_healthy_dip() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Healthy Dip.py")


def page_live_nse_screener() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Live NSE Screener.py")


def page_overbought_exit() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Overbought Exit.py")


def page_volume_no_confirm() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Volume No Confirm.py")


def page_buy_hold_avoid() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Buy Hold Avoid.py")


def page_high_profit_monopoly() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("High Profit Monopoly.py")


def page_high_profit_platform() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("High Profit Platform.py")


def page_high_profit_regulatory_moat() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("High Profit Regulatory Moat.py")


def page_high_profit_duopoly() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("High Profit Duopoly.py")


def page_high_profit_category_leader() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("High Profit Category Leader.py")


def page_multibagger() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Multibagger.py")


def page_proven_multibaggers() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Proven Multibaggers.py")


def page_popular_screens() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Popular Screens.py")


def page_algo_strategy_hub() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Algo Strategy Hub.py")


def page_paper_trading() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Paper Trading.py")


def page_intraday_autopilot() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Intraday Autopilot.py")


def page_corporate_analysis() -> None:
    try:
        from .corporate_analysis_page import render_corporate_analysis_page
    except ImportError:
        from corporate_analysis_page import render_corporate_analysis_page

    render_corporate_analysis_page()


def page_position_trading() -> None:
    try:
        from .position_trading_page import render_position_trading_page
    except ImportError:
        from position_trading_page import render_position_trading_page

    render_position_trading_page()


def page_etoro_trading() -> None:
    try:
        from .etoro_trading_page import render_etoro_trading_page
    except ImportError:
        from etoro_trading_page import render_etoro_trading_page

    render_etoro_trading_page()


def page_intrabot() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("IntraBot.py")


def page_intraday_screener() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Intraday Screener.py")


def page_gap_scanner() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Gap Scanner.py")


def page_icici_breeze_screener() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("ICICI Breeze Screener.py")


def page_icici_positions() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("ICICI Positions.py")


def page_intraday_guide() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Intraday Guide.py")


def page_news_scanner() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("News Scanner.py")


def page_weekly_swing_ath() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Weekly Swing ATH.py")


def page_longterm_ath() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Long-Term ATH.py")


def page_ath_playbook() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("ATH Playbook.py")


def page_stage2_momentum() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Stage 2 Momentum.py")


def page_volume_gravity() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Volume Gravity.py")


def page_markov_regime() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Markov Regime.py")


def page_central_brain() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Central Brain.py")


def page_niftyrisk() -> None:
    from niftyrisk_page import render_niftyrisk_page

    render_niftyrisk_page()


def page_buyback_screener() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Buyback Screener.py")


def page_bulk_order() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Bulk Order.py")


def page_nse_intraday_intel() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("NSE Intraday Intel.py")


def page_pre_investigation() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Pre-Investigation Links.py")


def page_peter_lynch() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Peter Lynch.py")


def page_fast_movers() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Fast Movers.py")


def page_btst_screener() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("BTST Screener.py")


def page_rsi_supertrend_audit() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("RSI Supertrend Audit.py")


def page_insider_trading() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Insider Trading.py")


def page_financially_free_swing() -> None:
    from financially_free_page import render_financially_free_page

    render_financially_free_page()


def page_volume_led_growth() -> None:
    from volume_led_page import render_volume_led_page

    render_volume_led_page()


def page_valuation_rulebook() -> None:
    from valuation_model_page import render_valuation_rulebook_page

    render_valuation_rulebook_page()


def page_earnings_surprise() -> None:
    from earnings_surprise_page import render_earnings_surprise_page

    render_earnings_surprise_page()


def page_pead_screener() -> None:
    from pead_page import render_pead_page

    render_pead_page()


def page_bonds_treasury() -> None:
    from bonds_treasury_page import render_bonds_treasury_page

    render_bonds_treasury_page()


def page_below_median_pe() -> None:
    from below_median_pe_page import render_below_median_pe_page

    render_below_median_pe_page()


def page_investment_course() -> None:
    from investment_course_page import render_investment_course_page

    render_investment_course_page()


def page_value_growth() -> None:
    from value_growth_page import render_value_growth_page

    render_value_growth_page()


def page_fundamental_screener() -> None:
    from fundamental_screener_page import render_fundamental_screener_page

    render_fundamental_screener_page()


def page_multibagger_patterns() -> None:
    from multibagger_patterns_page import render_multibagger_patterns_page

    render_multibagger_patterns_page()


def page_crisis_value() -> None:
    from stocksight_page_loader import exec_stocksight_page

    exec_stocksight_page("Crisis Value.py")


__all__ = [
    "page_stocksight",
    "page_watchlist_cross_scan",
    "page_scan_history",
    "page_portfolio",
    "page_finance_hub",
    "page_market_report",
    "page_india_market_report",
    "page_breakout_momentum",
    "page_oversold_bounce",
    "page_extreme_oversold",
    "page_value_technical",
    "page_healthy_dip",
    "page_live_nse_screener",
    "page_overbought_exit",
    "page_volume_no_confirm",
    "page_buy_hold_avoid",
    "page_high_profit_monopoly",
    "page_high_profit_platform",
    "page_high_profit_regulatory_moat",
    "page_high_profit_duopoly",
    "page_high_profit_category_leader",
    "page_multibagger",
    "page_proven_multibaggers",
    "page_popular_screens",
    "page_algo_strategy_hub",
    "page_paper_trading",
    "page_intraday_autopilot",
    "page_intrabot",
    "page_intraday_screener",
    "page_gap_scanner",
    "page_icici_breeze_screener",
    "page_icici_positions",
    "page_intraday_guide",
    "page_news_scanner",
    "page_weekly_swing_ath",
    "page_longterm_ath",
    "page_ath_playbook",
    "page_stage2_momentum",
    "page_volume_gravity",
    "page_markov_regime",
    "page_central_brain",
    "page_niftyrisk",
    "page_buyback_screener",
    "page_bulk_order",
    "page_nse_intraday_intel",
    "page_pre_investigation",
    "page_peter_lynch",
    "page_fast_movers",
    "page_btst_screener",
    "page_rsi_supertrend_audit",
    "page_insider_trading",
    "page_financially_free_swing",
    "page_volume_led_growth",
    "page_crisis_value",
    "page_valuation_rulebook",
    "page_earnings_surprise",
    "page_pead_screener",
    "page_bonds_treasury",
    "page_below_median_pe",
    "page_investment_course",
    "page_value_growth",
    "page_fundamental_screener",
    "page_multibagger_patterns",
]
